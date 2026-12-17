package main

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"html/template"
	"math/big"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"sync"
	"time"
)

const lanPort = 8502

type lanInterface struct {
	Name    string `json:"name"`
	IP      string `json:"ip"`
	Network string `json:"network"`
}

func eligibleInterface(n net.Interface) bool {
	if n.Flags&net.FlagUp == 0 || n.Flags&net.FlagBroadcast == 0 ||
		n.Flags&(net.FlagLoopback|net.FlagPointToPoint) != 0 || len(n.HardwareAddr) == 0 {
		return false
	}
	name := strings.ToLower(n.Name)
	if runtime.GOOS == "darwin" && !strings.HasPrefix(name, "en") {
		return false
	}
	for _, part := range []string{"virtual", "vethernet", "vpn", "bridge", "vmware", "tailscale", "wireguard", "tunnel", "docker", "utun", "vbox", "zerotier"} {
		if strings.Contains(name, part) {
			return false
		}
	}
	return true
}

func localInterfaces() []lanInterface {
	var result []lanInterface
	all, _ := net.Interfaces()
	for _, n := range all {
		if !eligibleInterface(n) {
			continue
		}
		addresses, _ := n.Addrs()
		for _, address := range addresses {
			ip, network, err := net.ParseCIDR(address.String())
			if err != nil || ip.To4() == nil || !ip.IsPrivate() {
				continue
			}
			ones, bits := network.Mask.Size()
			if bits != 32 || ones < 8 || ones >= 32 {
				continue
			}
			result = append(result, lanInterface{n.Name, ip.String(), network.String()})
		}
	}
	sort.Slice(result, func(i, j int) bool { return result[i].Name+result[i].IP < result[j].Name+result[j].IP })
	return result
}

type lanStatus struct {
	Interfaces  []lanInterface `json:"interfaces"`
	URL         string         `json:"url"`
	QR          template.URL   `json:"qr,omitempty"`
	Activity    lanActivity    `json:"activity"`
	Code        string         `json:"code"`
	Fingerprint string         `json:"fingerprint"`
	Error       string         `json:"error"`
}

type lanManager struct {
	mu         sync.Mutex
	path       string
	dashboard  *url.URL
	active     *lanGateway
	issue      string
	interfaces func() []lanInterface
}

func newLAN(root string) *lanManager {
	return &lanManager{path: filepath.Join(root, "lan-network.json"), interfaces: localInterfaces}
}

// Only the owner's explicit choice of interface and subnet is persisted.
// Passwords, browser cookies and the TLS private key live in this process.
func (m *lanManager) ready(address string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	target, err := url.Parse(address)
	if err != nil || target.Scheme != "http" || target.Hostname() != "127.0.0.1" || target.Port() == "" {
		return
	}
	m.dashboard = target
	data, err := os.ReadFile(m.path)
	if err != nil {
		return
	}
	var saved lanInterface
	if json.Unmarshal(data, &saved) != nil {
		return
	}
	for _, n := range m.interfaces() {
		if n.Name == saved.Name && n.Network == saved.Network {
			m.enable(n, false)
			return
		}
	}
	m.issue = "Сеть изменилась. Выберите доступное подключение и включите доступ заново."
}

func (m *lanManager) stop() {
	if m.active != nil {
		m.active.close()
		m.active = nil
	}
}

func (m *lanManager) close() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.stop()
	m.dashboard = nil
}

func (m *lanManager) watch(ctx context.Context) {
	ticker := time.NewTicker(5 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			m.mu.Lock()
			if m.active != nil {
				m.checkNetwork(m.interfaces())
			}
			m.mu.Unlock()
		}
	}
}

func (m *lanManager) checkNetwork(items []lanInterface) {
	if m.active == nil {
		return
	}
	for _, n := range items {
		if n == m.active.network {
			return
		}
	}
	m.stop()
	m.issue = "Подключение изменилось. Доступ отключён. Проверьте сеть и включите его снова."
}

func (m *lanManager) enable(n lanInterface, remember bool) {
	if m.dashboard == nil {
		m.issue = "Дождитесь запуска научной панели."
		return
	}
	m.stop()
	gateway, err := startLAN(n, m.dashboard)
	if err != nil {
		m.issue = "Не удалось открыть адрес. Проверьте доступ к локальной сети и повторите попытку."
		return
	}
	m.active = gateway
	m.issue = ""
	if remember {
		b, _ := json.Marshal(n)
		if os.WriteFile(m.path, b, 0600) != nil {
			m.issue = "Доступ включён только до закрытия приложения. Сохранить настройку не удалось."
		}
	}
}

func (m *lanManager) update(action, ip string) lanStatus {
	m.mu.Lock()
	defer m.mu.Unlock()
	choices := m.interfaces()
	m.checkNetwork(choices)
	switch action {
	case "enable":
		m.issue = "Указанное подключение недоступно."
		for _, n := range choices {
			if n.IP == ip {
				m.enable(n, true)
				break
			}
		}
	case "disable":
		m.stop()
		m.issue = ""
		if err := os.Remove(m.path); err != nil && !errors.Is(err, os.ErrNotExist) {
			m.issue = "Доступ отключён, но сохранить изменение не удалось."
		}
	case "rotate":
		if m.active != nil {
			m.enable(m.active.network, false)
		}
	}
	result := lanStatus{Interfaces: choices, Error: m.issue}
	if m.active != nil {
		result.URL = m.active.origin
		result.QR = m.active.qr
		result.Activity = m.active.activity()
		result.Code = m.active.code
		result.Fingerprint = m.active.fingerprint
	}
	return result
}

// This endpoint exists only on the local launcher's listener. The desktop UI
// calls it server-to-server and verifies the same launcher instance.
func (m *lanManager) control(w http.ResponseWriter, r *http.Request, identity session) {
	if r.Header.Get("Origin") != "" || r.Header.Get("X-GCRP-Panel") != version ||
		subtle.ConstantTimeCompare([]byte(r.Header.Get("X-GCRP-Instance")), []byte(identity.Instance)) != 1 {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	var action, ip string
	if r.Method == http.MethodPost {
		r.Body = http.MaxBytesReader(w, r.Body, 1024)
		action = r.PostFormValue("action")
		ip = r.PostFormValue("ip")
		if action != "enable" && action != "disable" && action != "rotate" {
			http.Error(w, "Bad action", http.StatusBadRequest)
			return
		}
	} else if r.Method != http.MethodGet {
		http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("X-GCRP-Instance", identity.Instance)
	json.NewEncoder(w).Encode(m.update(action, ip))
}

func newPairCode() (string, error) {
	value, err := rand.Int(rand.Reader, big.NewInt(100000000))
	if err != nil {
		return "", err
	}
	return fmt.Sprintf("%08d", value.Int64()), nil
}
