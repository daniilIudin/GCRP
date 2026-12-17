package main

import (
	"bufio"
	"bytes"
	"crypto/x509"
	"encoding/base64"
	"encoding/json"
	"image/png"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

const sampleLAN = "https://192.168.1.17:8502"

func TestLANActivityExcludesOwnerAndFailedLogin(t *testing.T) {
	g := testLAN(t)
	g.network.IP = "192.168.1.17"
	g.markRemote(g.network.IP, &g.remote.Hello)
	owner := panelRequest(g, "/", "", nil)
	owner.RemoteAddr = g.network.IP + ":55000"
	runRequest(g, owner)
	if g.activity() != (lanActivity{}) {
		t.Fatal("own checks counted as a phone")
	}
	g.markRemote("192.168.1.28", &g.remote.Hello)
	if a := g.activity(); a.Hello == "" || a.Page != "" || a.Login != "" {
		t.Fatal("TLS attempt is not a login")
	}
	runRequest(g, panelRequest(g, "/", "", nil))
	runRequest(g, panelRequest(g, "/pair", "code=bad", nil))
	if a := g.activity(); a.Page == "" || a.Login != "" {
		t.Fatal("invalid code counted as a login")
	}
	pair(t, g)
	if g.activity().Login == "" {
		t.Fatal("missing successful login")
	}
}

func TestLANQRForLocalLauncher(t *testing.T) {
	qr := lanQR(sampleLAN)
	data, err := base64.StdEncoding.DecodeString(strings.TrimPrefix(string(qr), "data:image/png;base64,"))
	if err != nil {
		t.Fatal(err)
	}
	img, err := png.Decode(bytes.NewReader(data))
	if err != nil || img.Bounds().Dx() != img.Bounds().Dy() || img.Bounds().Dx() < 150 {
		t.Fatal("invalid QR image")
	}
	var page bytes.Buffer
	state := status{URL: "http://127.0.0.1:1234", LAN: lanStatus{URL: sampleLAN, QR: qr}}
	if err := startPage.Execute(&page, state); err != nil || !strings.Contains(page.String(), `src="data:image/png;base64,`) {
		t.Fatal("missing QR in launcher")
	}
	state.LAN = lanStatus{}
	page.Reset()
	if err := startPage.Execute(&page, state); err != nil || strings.Contains(page.String(), "data:image/png") {
		t.Fatal("disabled LAN must not include QR")
	}
}

func TestLANRedirectsOnlyPlainLandingPage(t *testing.T) {
	const host = "192.168.1.17:8502"
	for _, tc := range []struct {
		request  string
		redirect bool
	}{
		{"GET / HTTP/1.1\r\nHost: " + host, true},
		{"HEAD / HTTP/1.1\r\nHost: " + host, true},
		{"GET /?code=untrusted HTTP/1.1\r\nHost: " + host, true},
		{"GET / HTTP/1.1\r\nHost: other.invalid", false},
		{"GET http://other.invalid/ HTTP/1.1\r\nHost: " + host, false},
		{"GET /_stcore/stream HTTP/1.1\r\nHost: " + host, false},
		{"GET / HTTP/1.1\r\nHost: " + host + "\r\nUpgrade: websocket", false},
		{"GET / HTTP/1.1\r\nHost: " + host + "\r\nContent-Length: 3", false},
		{"GET / HTTP/1.1\r\nHost: " + host + "\r\nX-Test: " + strings.Repeat("z", 33<<10), false},
	} {
		client, server := net.Pipe()
		client.SetDeadline(time.Now().Add(3 * time.Second))
		done := make(chan struct{})
		go func() {
			defer close(done)
			defer server.Close()
			conn := &lanEntryConn{Conn: server, origin: sampleLAN}
			if n, err := conn.Read(make([]byte, 5)); n != 0 || err != io.EOF {
				t.Error("plaintext landing request passed to TLS")
			}
		}()
		// Split the method across two packets.
		io.WriteString(client, tc.request[:2])
		io.WriteString(client, tc.request[2:]+"\r\n\r\n")
		resp, err := http.ReadResponse(bufio.NewReader(client), nil)
		client.Close()
		<-done
		if !tc.redirect {
			if err == nil {
				t.Error("unexpected response to invalid request")
			}
			continue
		}
		if err != nil || resp.StatusCode != 302 || resp.Header.Get("Location") != sampleLAN+"/" ||
			resp.Header.Get("Cache-Control") != "no-store" || resp.ContentLength != 0 || len(resp.Cookies()) != 0 {
			t.Fatalf("unexpected redirect: %v", err)
		}
	}
}

func TestLANEntryPreservesTLSAndNeverRedirectsPost(t *testing.T) {
	for _, input := range [][]byte{
		{22, 3, 1, 0, 9, 1, 0, 0, 5, 3, 3, 0, 0, 0},
		[]byte("POST /pair HTTP/1.1\r\nHost: 192.168.1.17:8502\r\n\r\n"),
		{22, 3},
	} {
		client, server := net.Pipe()
		server.SetDeadline(time.Now().Add(3 * time.Second))
		go func() {
			defer client.Close()
			client.Write(input[:1])
			client.Write(input[1:])
		}()
		got, err := io.ReadAll(&lanEntryConn{Conn: server, origin: sampleLAN})
		server.Close()
		if err != nil || !bytes.Equal(got, input) {
			t.Fatal("TLS input changed")
		}
	}
}

func testLAN(t *testing.T) *lanGateway {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-GCRP-Remote") != "lan" || r.Host != "192.168.1.17:8502" ||
			r.Header.Get("X-GCRP-Instance") != "" || r.Header.Get("Authorization") != "" ||
			strings.Contains(r.Header.Get("Cookie"), pairingCookie) ||
			strings.Contains(r.Header.Get("Sec-WebSocket-Protocol"), "unexpected") {
			t.Error("unexpected upstream headers")
		}
		w.Write([]byte("panel"))
	}))
	t.Cleanup(backend.Close)
	target, _ := url.Parse(backend.URL)
	_, subnet, _ := net.ParseCIDR("192.168.1.0/24")
	return &lanGateway{origin: sampleLAN, subnet: subnet, key: []byte(randomID()), code: "02156789", proxy: dashboardProxy(target)}
}

func panelRequest(g *lanGateway, path, body string, session *http.Cookie) *http.Request {
	method := "GET"
	if body != "" {
		method = "POST"
	}
	req := httptest.NewRequest(method, g.origin+path, strings.NewReader(body))
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("Origin", g.origin)
	req.RemoteAddr = "192.168.1.28:53103"
	if session != nil {
		req.AddCookie(session)
	}
	return req
}

func runRequest(g *lanGateway, r *http.Request) *httptest.ResponseRecorder {
	out := httptest.NewRecorder()
	g.ServeHTTP(out, r)
	return out
}

func pair(t *testing.T, g *lanGateway) *http.Cookie {
	r := panelRequest(g, "/pair", "code="+g.code, nil)
	out := runRequest(g, r)
	cookies := out.Result().Cookies()
	if out.Code != 303 || len(cookies) != 1 || !cookies[0].Secure || !cookies[0].HttpOnly ||
		cookies[0].SameSite != http.SameSiteStrictMode || cookies[0].Path != "/" {
		t.Fatal("pairing must issue a protected cookie")
	}
	return cookies[0]
}

func TestLANRequiresCodeForPagesMediaAndSocket(t *testing.T) {
	g := testLAN(t)
	for _, path := range []string{"/", "/static/foo.js", "/media/a", "/_stcore/health", "/_stcore/stream", "/sessions"} {
		out := runRequest(g, panelRequest(g, path, "", nil))
		want := http.StatusUnauthorized
		if path == "/" {
			want = 200
			if out.Header().Get("Referrer-Policy") != "same-origin" {
				t.Fatal("pairing form must preserve same-origin POSTs")
			}
		}
		body := out.Body.String()
		if out.Code != want || strings.Contains(body, g.code) || strings.Contains(body, "panel") {
			t.Fatalf("unexpected anonymous response for %q: %d", path, out.Code)
		}
	}
	c := pair(t, g)
	for _, path := range []string{"/", "/_stcore/health", "/_stcore/stream", "/media/test"} {
		req := panelRequest(g, path, "", c)
		req.Header.Set("X-GCRP-Remote", "local")
		req.Header.Set("X-GCRP-Instance", "unexpected")
		req.Header.Set("Authorization", "unexpected")
		if path == "/_stcore/stream" {
			req.Header.Set("Sec-WebSocket-Protocol", "streamlit, foo, unexpected")
		}
		out := runRequest(g, req)
		if out.Code != 200 || out.Body.String() != "panel" {
			t.Fatalf("proxy %s failed %d", path, out.Code)
		}
	}
	for _, path := range []string{"/lan", "/sessions", "/stop", "/open", "/status", "/identity", "/retry"} {
		if runRequest(g, panelRequest(g, path, "", c)).Code != 404 {
			t.Fatalf("management endpoint %s", path)
		}
	}
	if runRequest(g, panelRequest(g, "/stop", "control=value", c)).Code != 405 {
		t.Fatal("control allowed")
	}
}

func TestLANChecksClientAddressHostOriginAndAge(t *testing.T) {
	g := testLAN(t)
	cookie := pair(t, g)
	for _, modify := range []func(*http.Request){
		func(r *http.Request) { r.RemoteAddr = "192.168.2.12:80" },
		func(r *http.Request) { r.RemoteAddr = "192.168.1.29:80" },
		func(r *http.Request) { r.Host = "127.0.0.1:7777" },
		func(r *http.Request) { r.Header.Set("Origin", "https://another.invalid") },
		func(r *http.Request) { r.Header.Del("Origin") },
		func(r *http.Request) {
			r.Header.Set("Cookie", pairingCookie+"="+g.session("192.168.1.28", time.Now().Unix()-5))
		},
	} {
		req := panelRequest(g, "/_stcore/stream", "", cookie)
		modify(req)
		if runRequest(g, req).Code < 400 {
			t.Fatal("invalid socket request accepted")
		}
	}
	if out := runRequest(g, panelRequest(g, "/pair?code="+g.code, "invalid=value", nil)); out.Code != 401 {
		t.Fatal("URL code accepted")
	}
	g.key = []byte(randomID())
	if runRequest(g, panelRequest(g, "/_stcore/health", "", cookie)).Code != 401 {
		t.Fatal("old cookie reusable")
	}
}

func TestLANLoginLimit(t *testing.T) {
	g := testLAN(t)
	for i := 0; i < 6; i++ {
		if runRequest(g, panelRequest(g, "/pair", "code=00000000", nil)).Code != 401 {
			t.Fatal("wrong response to invalid code")
		}
	}
	if runRequest(g, panelRequest(g, "/pair", "code="+g.code, nil)).Code != 429 {
		t.Fatal("missing retry delay")
	}
	g.reset = time.Now().Add(-time.Second)
	pair(t, g)
}

func TestLANControlIsLocalAndDisabledByDefault(t *testing.T) {
	root := t.TempDir()
	m := newLAN(root)
	m.interfaces = func() []lanInterface { return []lanInterface{{"en0", "192.168.1.10", "192.168.1.0/24"}} }
	m.ready("http://127.0.0.1:1234")
	if m.active != nil {
		t.Fatal("network unexpectedly enabled")
	}
	id := session{Instance: randomID()}
	for _, ok := range []bool{false, true} {
		r := httptest.NewRequest("GET", "http://127.0.0.1/lan", nil)
		r.Header.Set("X-GCRP-Panel", version)
		if ok {
			r.Header.Set("X-GCRP-Instance", id.Instance)
		}
		out := httptest.NewRecorder()
		m.control(out, r, id)
		if (out.Code == 200) != ok {
			t.Fatal("management authorization")
		}
		r.Header.Set("Origin", sampleLAN)
		out = httptest.NewRecorder()
		m.control(out, r, id)
		if out.Code != 403 {
			t.Fatal("browser origin allowed")
		}
	}
	saved, _ := json.Marshal(lanInterface{"en0", "192.168.2.1", "192.168.2.0/24"})
	os.WriteFile(filepath.Join(root, "lan-network.json"), saved, 0600)
	m.ready("http://127.0.0.1:1234")
	if m.active != nil || m.issue == "" {
		t.Fatal("restored on wrong subnet")
	}
	if m.update("enable", "127.0.0.1").URL != "" {
		t.Fatal("accepted arbitrary IP")
	}
	m.update("disable", "")
	if _, err := os.Stat(m.path); !os.IsNotExist(err) {
		t.Fatal("preference not removed")
	}
	m.close()
}

func TestLANCertificateAndAddressValidation(t *testing.T) {
	cert, pin, err := lanCertificate(net.ParseIP("192.168.1.23"))
	if err != nil || len(pin) != 64 {
		t.Fatal("no fingerprint")
	}
	leaf, err := x509.ParseCertificate(cert.Certificate[0])
	if err != nil || leaf.VerifyHostname("192.168.1.23") != nil || leaf.VerifyHostname("localhost") == nil {
		t.Fatal("unexpected SAN")
	}
	dashboard, _ := url.Parse("http://127.0.0.1:8080")
	for _, ip := range []string{"0.0.0.0", "127.0.0.1", "192.168.3.1", "203.0.113.1", "::1"} {
		if _, err := startLAN(lanInterface{"test", ip, "192.168.1.0/24"}, dashboard); err == nil {
			t.Fatal("invalid address")
		}
	}
}

func TestLANClosingInterruptsTrackedSockets(t *testing.T) {
	a, b := net.Pipe()
	defer b.Close()
	g := testLAN(t)
	c := &trackedLAN{Conn: a, g: g}
	g.connections = map[*trackedLAN]struct{}{c: {}}
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	g.listener = listener
	g.cancel = func() {}
	g.server = &http.Server{}
	g.close()
	b.SetReadDeadline(time.Now().Add(time.Second))
	if _, err = b.Read(make([]byte, 1)); err != io.EOF || len(g.connections) != 0 {
		t.Fatal("socket left connected")
	}
}
