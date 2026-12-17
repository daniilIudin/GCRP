package main

import (
	"bytes"
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

func TestStalePIDDoesNotPreventLockAcquisition(t *testing.T) {
	app := application{root: t.TempDir()}
	if err := os.MkdirAll(app.sessionDir(), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(app.sessionDir(), "running.lock"), []byte("999999999\n"), 0600); err != nil {
		t.Fatal(err)
	}
	lock, address, err := app.acquireLauncher(context.Background(), false)
	if err != nil || lock == nil || address != "" {
		t.Fatalf("old PID should not prevent a new owner: lock=%v, URL=%q, error=%v", lock, address, err)
	}
	lock.Close()
}

func TestNewDashboardCanOpenWithLegacyLauncherLocked(t *testing.T) {
	app := application{root: t.TempDir()}
	legacy, err := lockFile(filepath.Join(app.root, "running.lock"))
	if err != nil {
		t.Fatal(err)
	}
	defer legacy.Close()
	latest, address, err := app.acquireLauncher(context.Background(), false)
	if err != nil || latest == nil || address != "" {
		t.Fatalf("new release must own a separate launcher: lock=%v, URL=%q, error=%v", latest, address, err)
	}
	defer latest.Close()
	if repeated, err := lockFile(filepath.Join(app.sessionDir(), "running.lock")); !errors.Is(err, errBusy) {
		if repeated != nil {
			repeated.Close()
		}
		t.Fatalf("same release must use a single launcher: %v", err)
	}
}

func TestLiveURLRequiresMatchingProcessAndSession(t *testing.T) {
	app := application{root: t.TempDir()}
	if err := os.MkdirAll(app.sessionDir(), 0700); err != nil {
		t.Fatal(err)
	}
	identity := session{PID: os.Getpid(), Instance: strings.Repeat("a", 48)}
	server := httptest.NewServer(http.HandlerFunc(func(response http.ResponseWriter, _ *http.Request) {
		response.Header().Set("X-GCRP-PID", strconv.Itoa(identity.PID))
		response.Header().Set("X-GCRP-Instance", identity.Instance)
		response.WriteHeader(http.StatusNoContent)
	}))
	defer server.Close()
	identity.URL = server.URL
	wrong := session{URL: identity.URL, PID: identity.PID, Instance: strings.Repeat("b", 48)}
	if err := app.writeSession(wrong); err != nil {
		t.Fatal(err)
	}
	if address := app.liveURL(context.Background()); address != "" {
		t.Fatalf("reused port must not pass session validation: %s", address)
	}
	if err := os.Remove(app.sessionPath()); err != nil {
		t.Fatal(err)
	}
	if err := app.writeSession(identity); err != nil {
		t.Fatal(err)
	}
	if address := app.liveURL(context.Background()); address != identity.URL {
		t.Fatalf("expected the verified URL %s, got %s", identity.URL, address)
	}
}

func TestUTF8LogKeepsCyrillicSplitAcrossWrites(t *testing.T) {
	var output bytes.Buffer
	log := utf8Log{output: &output}
	message := []byte("Проверка")
	log.Write(message[:1])
	log.Write(message[1:])
	log.Write([]byte{0xff})
	log.flush()
	if output.String() != "Проверка\uFFFD" {
		t.Fatalf("invalid log encoding: %q", output.String())
	}
}

func TestPanelSessionsAndStopRequireSeparateRequests(t *testing.T) {
	app := application{root: t.TempDir()}
	id, control := session{Instance: randomID()}, randomID()
	for _, test := range []struct {
		method, panel string
		want          int
	}{
		{"GET", "", 403}, {"GET", "0.0.1", 403}, {"POST", version, 403}, {"GET", version, 200},
	} {
		req := httptest.NewRequest(test.method, "/sessions", nil)
		req.Header.Set("X-GCRP-Panel", test.panel)
		out := httptest.NewRecorder()
		app.panelSessions(out, req, id, control)
		if out.Code != test.want {
			t.Errorf("sessions: got %d, want %d", out.Code, test.want)
		}
		if out.Code == 200 {
			if out.Header().Get("X-GCRP-Instance") != id.Instance || !strings.Contains(out.Body.String(), control) ||
				!strings.Contains(out.Body.String(), `"others":[]`) {
				t.Fatal("missing session metadata")
			}
		} else if strings.Contains(out.Body.String(), control) {
			t.Fatal("unexpected control disclosure")
		}
	}
	for _, test := range []struct {
		method, path, body string
		want               bool
	}{
		{"GET", "/stop?control=" + control, "", false},
		{"POST", "/stop?control=" + control, "", false},
		{"POST", "/stop", "control=" + id.Instance, false},
		{"POST", "/stop", "control=" + control, true},
	} {
		req := httptest.NewRequest(test.method, test.path, strings.NewReader(test.body))
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		if validControl(req, control) != test.want {
			t.Fatal("invalid shutdown authorization")
		}
	}
}

func TestExitResponseHasNoRefreshOrStopForm(t *testing.T) {
	var out bytes.Buffer
	err := startPage.Execute(&out, status{Closing: true, Stage: "Сеанс завершён", Version: version,
		OtherSessions: []otherSession{{"GCRP previous", "http://127.0.0.1:12678"}}})
	html := out.String()
	if err != nil || !strings.Contains(html, "Сеанс завершён") || !strings.Contains(html, "GCRP previous") ||
		strings.Contains(html, "<form") || strings.Contains(html, "refresh") || strings.Contains(html, "<progress") {
		t.Fatalf("unexpected stop response: %v %s", err, html)
	}
}
