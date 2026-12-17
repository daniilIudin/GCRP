package main

import (
	"bufio"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"html/template"
	"io"
	"log"
	"math/big"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"

	qrcode "github.com/skip2/go-qrcode"
)

const pairingCookie = "__Host-GCRP-LAN"

type lanGateway struct {
	network                   lanInterface
	subnet                    *net.IPNet
	origin, code, fingerprint string
	qr                        template.URL
	key                       []byte
	proxy                     *httputil.ReverseProxy
	server                    *http.Server
	listener                  net.Listener
	cancel                    context.CancelFunc
	lock                      sync.Mutex
	closed                    bool
	connections               map[*trackedLAN]struct{}
	attempts                  map[string]int
	reset                     time.Time
	remote                    lanActivity
}

// Keep only the latest time at each stage for this gateway. There is no
// device history. Probes from the owner computer do not count as a phone.
type lanActivity struct {
	Hello string `json:"hello"`
	Page  string `json:"page"`
	Login string `json:"login"`
}

func (g *lanGateway) markRemote(ip string, stage *string) {
	if ip == g.network.IP {
		return
	}
	g.lock.Lock()
	defer g.lock.Unlock()
	*stage = time.Now().Format("15:04:05")
}

func (g *lanGateway) activity() lanActivity {
	g.lock.Lock()
	defer g.lock.Unlock()
	return g.remote
}

func (g *lanGateway) clientHello(hello *tls.ClientHelloInfo) (*tls.Config, error) {
	if ip, _, err := net.SplitHostPort(hello.Conn.RemoteAddr().String()); err == nil {
		g.markRemote(ip, &g.remote.Hello)
	}
	return nil, nil // use the listener's existing TLS configuration
}

// HTTP server shutdown does not close upgraded WebSocket connections.
// Track all accepted sockets so revoking access disconnects live dashboards.
type trackedLAN struct {
	net.Conn
	g *lanGateway
}

func (c *trackedLAN) Close() error {
	c.g.lock.Lock()
	delete(c.g.connections, c)
	c.g.lock.Unlock()
	return c.Conn.Close()
}

type lanListener struct {
	net.Listener
	g *lanGateway
}

func (l lanListener) Accept() (net.Conn, error) {
	for {
		conn, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		addr := conn.RemoteAddr().(*net.TCPAddr)
		if !addr.IP.IsPrivate() || !l.g.subnet.Contains(addr.IP) {
			conn.Close()
			continue
		}
		c := &trackedLAN{conn, l.g}
		l.g.lock.Lock()
		if l.g.closed {
			l.g.lock.Unlock()
			conn.Close()
			return nil, net.ErrClosed
		}
		l.g.connections[c] = struct{}{}
		l.g.lock.Unlock()
		return &lanEntryConn{Conn: c, origin: l.g.origin}, nil
	}
}

// A bare IP:port in an address bar can reach the TLS port as HTTP. Probe
// inside the server's per-connection handshake deadline, never in Accept.
// Only a request for the landing page can get an empty redirect. All
// application traffic, including the pairing form, stays behind TLS.
type lanEntryConn struct {
	net.Conn
	origin string
	once   sync.Once
	input  *bufio.Reader
}

func (c *lanEntryConn) Read(p []byte) (int, error) {
	c.once.Do(func() {
		in := bufio.NewReader(c.Conn)
		prefix, err := in.Peek(5)
		if err != nil || (string(prefix[:4]) != "GET " && string(prefix) != "HEAD ") {
			c.input = in // TLS must receive every byte, including the prefix.
			return
		}
		req, err := http.ReadRequest(bufio.NewReader(io.LimitReader(in, 32<<10)))
		if err != nil || req.URL.Path != "/" || req.URL.IsAbs() || "https://"+req.Host != c.origin ||
			req.ContentLength != 0 || len(req.TransferEncoding) != 0 || req.Header.Get("Upgrade") != "" {
			return
		}
		// Neither the Host header nor the query string supplies the destination.
		fmt.Fprintf(c.Conn, "HTTP/1.1 302 Found\r\nLocation: %s/\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", c.origin)
	})
	if c.input == nil {
		return 0, io.EOF
	}
	return c.input.Read(p)
}

func (g *lanGateway) close() {
	g.cancel()
	g.lock.Lock()
	g.closed = true
	var all []*trackedLAN
	for conn := range g.connections {
		all = append(all, conn)
	}
	g.lock.Unlock()
	g.listener.Close()
	for _, conn := range all {
		conn.Close()
	}
	g.server.Close()
	g.proxy.Transport.(*http.Transport).CloseIdleConnections()
}

func lanCertificate(ip net.IP) (tls.Certificate, string, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return tls.Certificate{}, "", err
	}
	serial, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 128))
	if err != nil {
		return tls.Certificate{}, "", err
	}
	now := time.Now()
	cert := &x509.Certificate{SerialNumber: serial, Subject: pkix.Name{CommonName: "GCRP LAN"},
		IPAddresses: []net.IP{ip}, NotBefore: now.Add(-5 * time.Minute), NotAfter: now.Add(365 * 24 * time.Hour),
		KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	raw, err := x509.CreateCertificate(rand.Reader, cert, cert, &key.PublicKey, key)
	if err != nil {
		return tls.Certificate{}, "", err
	}
	hash := sha256.Sum256(raw)
	return tls.Certificate{Certificate: [][]byte{raw}, PrivateKey: key}, strings.ToUpper(hex.EncodeToString(hash[:])), nil
}

// Only the public listener origin goes into the QR. Never encode any of
// the pairing credentials. The PNG is generated locally once per binding.
func lanQR(origin string) template.URL {
	png, err := qrcode.Encode(origin, qrcode.Medium, -6)
	if err != nil {
		return ""
	}
	return template.URL("data:image/png;base64," + base64.StdEncoding.EncodeToString(png))
}

func startLAN(n lanInterface, target *url.URL) (*lanGateway, error) {
	ip := net.ParseIP(n.IP)
	_, subnet, err := net.ParseCIDR(n.Network)
	if err != nil || ip.To4() == nil || !ip.IsPrivate() || !subnet.Contains(ip) ||
		target.Scheme != "http" || target.Hostname() != "127.0.0.1" {
		return nil, errors.New("invalid LAN binding")
	}
	cert, pin, err := lanCertificate(ip)
	if err != nil {
		return nil, err
	}
	code, err := newPairCode()
	if err != nil {
		return nil, err
	}
	listener, err := net.Listen("tcp4", net.JoinHostPort(n.IP, strconv.Itoa(lanPort)))
	if err != nil {
		listener, err = net.Listen("tcp4", net.JoinHostPort(n.IP, "0"))
	}
	if err != nil {
		return nil, err
	}
	ctx, cancel := context.WithCancel(context.Background())
	gateway := &lanGateway{network: n, subnet: subnet, origin: "https://" + listener.Addr().String(),
		key: []byte(randomID()), code: code, fingerprint: pin, listener: listener, cancel: cancel,
		connections: make(map[*trackedLAN]struct{}), proxy: dashboardProxy(target)}
	gateway.qr = lanQR(gateway.origin)
	gateway.server = &http.Server{Handler: gateway, ReadHeaderTimeout: 8 * time.Second, ReadTimeout: 30 * time.Second,
		IdleTimeout: 75 * time.Second, MaxHeaderBytes: 32768, ErrorLog: log.New(io.Discard, "", 0),
		BaseContext: func(net.Listener) context.Context { return ctx }}
	secure := tls.NewListener(lanListener{listener, gateway}, &tls.Config{
		GetConfigForClient: gateway.clientHello,
		MinVersion:         tls.VersionTLS12, Certificates: []tls.Certificate{cert}, NextProtos: []string{"http/1.1"}})
	go gateway.server.Serve(secure)
	return gateway, nil
}

func dashboardProxy(target *url.URL) *httputil.ReverseProxy {
	return &httputil.ReverseProxy{
		Transport: &http.Transport{Proxy: nil, IdleConnTimeout: 60 * time.Second, ResponseHeaderTimeout: 60 * time.Second},
		ErrorLog:  log.New(io.Discard, "", 0),
		Rewrite: func(p *httputil.ProxyRequest) {
			p.SetURL(target)
			// Preserve the validated public origin for Streamlit's same-origin check.
			p.Out.Host = p.In.Host
			for key := range p.Out.Header {
				lower := strings.ToLower(key)
				if strings.HasPrefix(lower, "x-gcrp-") || strings.HasPrefix(lower, "x-forwarded-") || lower == "authorization" {
					p.Out.Header.Del(key)
				}
			}
			p.Out.Header.Set("X-GCRP-Remote", "lan")
			p.Out.Header.Del("Cookie")
			for _, cookie := range p.In.Cookies() {
				if cookie.Name != pairingCookie {
					p.Out.AddCookie(cookie)
				}
			}
			// Do not accept a client-supplied Streamlit session ID from a
			// different dashboard. Keep only the protocol and XSRF token.
			if p.In.URL.Path == "/_stcore/stream" {
				protocols := strings.Split(p.In.Header.Get("Sec-WebSocket-Protocol"), ",")
				p.Out.Header.Set("Sec-WebSocket-Protocol", strings.Join(protocols[:min(2, len(protocols))], ","))
			}
		},
		ModifyResponse: func(resp *http.Response) error {
			resp.Header.Del("Access-Control-Allow-Origin")
			resp.Header.Del("Access-Control-Allow-Credentials")
			resp.Header.Set("Cache-Control", "private, no-store")
			return nil
		},
	}
}

func (g *lanGateway) session(ip string, until int64) string {
	nonce := strconv.FormatInt(until, 10)
	mac := hmac.New(sha256.New, g.key)
	fmt.Fprintf(mac, "%s|%s|%s", g.origin, ip, nonce)
	return nonce + "." + hex.EncodeToString(mac.Sum(nil))
}

func (g *lanGateway) allowed(r *http.Request, ip string) bool {
	c, err := r.Cookie(pairingCookie)
	if err != nil {
		return false
	}
	stamp, _, ok := strings.Cut(c.Value, ".")
	until, err := strconv.ParseInt(stamp, 10, 64)
	return ok && err == nil && until > time.Now().Unix() && hmac.Equal([]byte(c.Value), []byte(g.session(ip, until)))
}

func (g *lanGateway) login(w http.ResponseWriter, r *http.Request, ip string) {
	r.Body = http.MaxBytesReader(w, r.Body, 1024)
	pass := strings.TrimSpace(r.PostFormValue("code"))
	now := time.Now()
	g.lock.Lock()
	if now.After(g.reset) {
		g.attempts = make(map[string]int)
		g.reset = now.Add(time.Minute)
	}
	blocked := g.attempts[ip] >= 6 || g.attempts["all"] >= 30
	if !blocked {
		g.attempts[ip]++
		g.attempts["all"]++
	}
	g.lock.Unlock()
	if blocked {
		w.Header().Set("Retry-After", "60")
		renderLogin(w, http.StatusTooManyRequests, "Слишком много попыток. Повторите через минуту.")
		return
	}
	if subtle.ConstantTimeCompare([]byte(pass), []byte(g.code)) != 1 {
		renderLogin(w, http.StatusUnauthorized, "Код не подошёл. Проверьте его на основном компьютере.")
		return
	}
	const lifetime = 12 * 60 * 60
	g.markRemote(ip, &g.remote.Login)
	http.SetCookie(w, &http.Cookie{Name: pairingCookie, Value: g.session(ip, now.Unix()+lifetime),
		HttpOnly: true, Secure: true, SameSite: http.SameSiteStrictMode, Path: "/", MaxAge: lifetime})
	http.Redirect(w, r, "/", http.StatusSeeOther)
}

func (g *lanGateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	// Same-site form POSTs must keep their Origin for the pairing check.
	w.Header().Set("Referrer-Policy", "same-origin")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("X-Frame-Options", "DENY")
	ip, _, err := net.SplitHostPort(r.RemoteAddr)
	origin := r.Header.Get("Origin")
	ws := r.URL.Path == "/_stcore/stream"
	if err != nil || !net.ParseIP(ip).IsPrivate() || !g.subnet.Contains(net.ParseIP(ip)) ||
		"https://"+r.Host != g.origin || (origin != "" && origin != g.origin) ||
		(ws || r.Method == http.MethodPost) && origin != g.origin {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	if r.URL.Path == "/pair" && r.Method == http.MethodPost {
		g.login(w, r, ip)
		return
	}
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		http.Error(w, "Method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if !g.allowed(r, ip) {
		if r.URL.Path == "/" {
			if r.Method == http.MethodGet {
				g.markRemote(ip, &g.remote.Page)
			}
			renderLogin(w, http.StatusOK, "")
			return
		}
		http.Error(w, "Pairing required", http.StatusUnauthorized)
		return
	}
	switch r.URL.Path {
	case "/sessions", "/lan", "/stop", "/identity", "/status", "/retry", "/open":
		http.NotFound(w, r)
		return
	}
	if r.Header.Get("Upgrade") != "" && (!ws || !strings.EqualFold(r.Header.Get("Upgrade"), "websocket")) {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	g.proxy.ServeHTTP(w, r)
}

func renderLogin(w http.ResponseWriter, status int, message string) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
	w.WriteHeader(status)
	pairPage.Execute(w, message)
}

var pairPage = template.Must(template.New("pair").Parse(`<!doctype html>
<html lang="ru"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Подключение к GCRP</title><style>
*{box-sizing:border-box}body{margin:0;display:grid;min-height:100svh;place-items:center;color:#edf4ff;background:#0b1424;font:16px/1.55 system-ui}
main{width:min(430px,92vw);padding:clamp(20px,5vw,36px);background:#132139;border:1px solid #2b405b;border-radius:20px}
header{color:#6dd9cd;font-weight:650}h1{font-size:1.55rem;line-height:1.2}p,small{color:#bdcce1}label{font-size:.95rem}
input,button{display:block;border-radius:10px;padding:12px;width:100%;font:inherit}input{background:#0b1424;border:1px solid #486282;color:#fff;letter-spacing:.28em;font-size:1.32rem;text-align:center;margin:6px 0 14px}
button{background:#6dd9cd;color:#082329;border:0;font-weight:650;cursor:pointer}input:focus{outline:2px solid #6dd9cd}
[role=alert]{color:#ffb2ae}small{display:block;margin-top:16px}
</style></head><body><main>
<header>✦　GCRP · Локальная сеть</header><h1>Подключение к панели</h1>
<p>На основном компьютере откройте GCRP и нажмите «Локальная сеть» в боковом меню.</p>
<form method="post" action="/pair"><label for="code">Код из 8 цифр</label>
<input id="code" name="code" type="password" maxlength="8" minlength="8" pattern="[0-9]{8}" inputmode="numeric" autocomplete="one-time-code" required autofocus>
{{if .}}<p role="alert">{{.}}</p>{{end}}
<button>Открыть панель</button></form>
<small>Код выдаёт владелец компьютера. Ключ Gaia здесь не нужен.</small></main></body></html>`))
