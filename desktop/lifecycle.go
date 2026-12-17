package main

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"html/template"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"time"
)

type launchStep int

const (
	stepFiles launchStep = iota + 1
	stepPython
	stepEnvironment
	stepProxy
	stepPackages
	stepVerification
	stepDashboard
)

func (step launchStep) label() string {
	return [...]string{"Подготовка запуска", "Файлы приложения и начальный каталог", "Проверка Python 3.11",
		"Изолированное окружение Python", "Проверка подключения к PyPI", "Установка библиотек из PyPI",
		"Проверка установленных библиотек", "Запуск локальной панели"}[step]
}

func (step launchStep) failure() string {
	return [...]string{"Не удалось подготовить запуск.", "Не удалось распаковать файлы или создать ярлык.",
		"Установите 64-битный CPython 3.11 для этой платформы и нажмите «Повторить».",
		"Не удалось создать окружение Python. Проверьте доступ к папке GCRP и свободное место на диске.",
		"Проверьте настройки прокси и доступ к PyPI. Точная причина указана в техническом журнале.",
		"Не удалось установить библиотеки. Проверьте подключение к PyPI и свободное место на диске.",
		"Python не смог загрузить установленные библиотеки. Проверьте версию Python и требования системы.",
		"Локальная панель не запустилась или завершила работу. Попробуйте запустить её ещё раз."}[step]
}

type session struct {
	URL      string `json:"url"`
	PID      int    `json:"pid"`
	Instance string `json:"instance"`
}

var loopbackClient = &http.Client{
	Transport:     &http.Transport{Proxy: nil},
	Timeout:       time.Second,
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
}

func browse(ctx context.Context, address string) error {
	deadline, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	return openBrowser(deadline, address)
}

func dashboardResponsive(ctx context.Context, address string) bool {
	if address == "" {
		return false
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, address+"/_stcore/health", nil)
	if err != nil {
		return false
	}
	response, err := loopbackClient.Do(request)
	if err != nil {
		return false
	}
	defer response.Body.Close()
	return response.StatusCode == http.StatusOK
}

func (app *application) run(ctx context.Context, browser, installOnly bool) error {
	lock, address, err := app.acquireLauncher(ctx, installOnly)
	if err != nil {
		return err
	}
	if lock == nil {
		fmt.Println(address)
		if browser {
			return browse(ctx, address+"/open")
		}
		return nil
	}
	defer lock.Close()
	// The file may remain on disk after a crash. Only an open OS lock owns
	// the launcher; an old PID written in the file cannot block a new owner.
	if err := lock.Truncate(0); err != nil {
		return err
	}
	if _, err := fmt.Fprintf(lock, "%d\n", os.Getpid()); err != nil {
		return err
	}
	defer lock.Truncate(0)
	if err := os.Remove(app.sessionPath()); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	app.log, err = os.OpenFile(app.logPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0600)
	if err != nil {
		return err
	}
	defer app.log.Close()
	record := func(step launchStep) {
		fmt.Fprintf(app.log, "%s Этап %d/%d · %s\n", time.Now().Format(time.RFC3339), step, stepDashboard, step.label())
		fmt.Println(step.label())
	}
	if installOnly {
		if err := app.prepare(ctx, record); err != nil {
			fmt.Fprintln(app.log, err)
			return fmt.Errorf("%w (журнал: %s)", err, app.logPath)
		}
		return nil
	}
	return app.serve(ctx, browser, record)
}

func (app *application) sessionDir() string { return filepath.Join(app.root, "sessions", version) }

func (app *application) sessionPath() string { return filepath.Join(app.sessionDir(), "session.json") }

func (app *application) acquireLauncher(ctx context.Context, installOnly bool) (*os.File, string, error) {
	if err := os.MkdirAll(app.sessionDir(), 0700); err != nil {
		return nil, "", err
	}
	lockPath := filepath.Join(app.sessionDir(), "running.lock")
	for attempt := 0; attempt < 30; attempt++ {
		lock, err := lockFile(lockPath)
		if err == nil {
			return lock, "", nil
		}
		if !errors.Is(err, errBusy) {
			return nil, "", err
		}
		if installOnly {
			return nil, "", errors.New("закройте запущенный GCRP перед установкой обновления")
		}
		if address := app.liveURL(ctx); address != "" {
			return nil, address, nil
		}
		select {
		case <-ctx.Done():
			return nil, "", ctx.Err()
		case <-time.After(200 * time.Millisecond):
		}
	}
	return nil, "", errors.New("GCRP занят другим процессом. Остановите старый запуск и попробуйте снова")
}

func (app *application) liveURL(ctx context.Context) string {
	return verifiedSessionURL(ctx, app.sessionPath())
}

func verifiedSessionURL(ctx context.Context, path string) string {
	content, err := os.ReadFile(path)
	var current session
	if err != nil || json.Unmarshal(content, &current) != nil || current.PID <= 0 || len(current.Instance) != 48 {
		return ""
	}
	address, err := url.Parse(current.URL)
	if err != nil || address.Scheme != "http" || address.Hostname() != "127.0.0.1" || address.Port() == "" ||
		address.User != nil || address.Path != "" || address.RawQuery != "" || address.Fragment != "" {
		return ""
	}
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, current.URL+"/identity", nil)
	if err != nil {
		return ""
	}
	response, err := loopbackClient.Do(request)
	if err != nil {
		return ""
	}
	response.Body.Close()
	if response.StatusCode != http.StatusNoContent || response.Header.Get("X-GCRP-Instance") != current.Instance ||
		response.Header.Get("X-GCRP-PID") != strconv.Itoa(current.PID) {
		return ""
	}
	return current.URL
}

type otherSession struct {
	Name string `json:"name"`
	URL  string `json:"url"`
}

func (app *application) otherSessions(parent context.Context) []otherSession {
	ctx, cancel := context.WithTimeout(parent, time.Second)
	defer cancel()
	root := filepath.Join(app.root, "sessions")
	directories, _ := os.ReadDir(root)
	active := []otherSession{}
	if address := verifiedSessionURL(ctx, filepath.Join(app.root, "session.json")); address != "" {
		active = append(active, otherSession{"Сеанс предыдущей версии", address})
	}
	for _, directory := range directories {
		if !directory.IsDir() || directory.Name() == version {
			continue
		}
		if address := verifiedSessionURL(ctx, filepath.Join(root, directory.Name(), "session.json")); address != "" {
			active = append(active, otherSession{"GCRP " + directory.Name(), address})
		}
	}
	return active
}

type status struct {
	LAN                                          lanStatus
	LANCheck                                     bool
	Step                                         launchStep
	Stage, Error, URL, LogPath, Version, Control string
	Total                                        launchStep
	PanelUnavailable                             bool
	Closing                                      bool
	OtherSessions                                []otherSession
}

//go:embed startup.html
var startupHTML string

var startPage = template.Must(template.New("start").Parse(startupHTML))

func (app *application) panelSessions(w http.ResponseWriter, r *http.Request, identity session, control string) {
	if r.Method != http.MethodGet || r.Header.Get("X-GCRP-Panel") != version {
		http.Error(w, "Forbidden", http.StatusForbidden)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("X-GCRP-Instance", identity.Instance)
	json.NewEncoder(w).Encode(map[string]any{
		"version": version, "control": control, "others": app.otherSessions(r.Context()),
	})
}

func validControl(request *http.Request, control string) bool {
	return request.Method == http.MethodPost &&
		subtle.ConstantTimeCompare([]byte(request.PostFormValue("control")), []byte(control)) == 1
}

func randomID() string {
	buffer := make([]byte, 24)
	rand.Read(buffer)
	return hex.EncodeToString(buffer)
}

func (app *application) serve(parent context.Context, browser bool, record func(launchStep)) error {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	ctx, cancel := context.WithCancel(parent)
	defer cancel()
	address := listener.Addr().String()
	identity := session{URL: "http://" + address, PID: os.Getpid(), Instance: randomID()}
	control := randomID()
	lan := newLAN(app.root)
	defer lan.close()
	go lan.watch(ctx)
	current := status{Stage: launchStep(0).label(), LogPath: app.logPath, Version: version, Control: control, Total: stepDashboard}
	finished := make(chan struct{})
	var mu sync.Mutex
	retry := make(chan struct{}, 1)
	change := func(step launchStep) {
		mu.Lock()
		current.Step, current.Stage = step, step.label()
		mu.Unlock()
		record(step)
	}
	handler := http.HandlerFunc(func(response http.ResponseWriter, request *http.Request) {
		if request.Host != address {
			http.Error(response, "Bad host", http.StatusForbidden)
			return
		}
		response.Header().Set("Cache-Control", "no-store")
		response.Header().Set("X-Content-Type-Options", "nosniff")
		response.Header().Set("Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
		response.Header().Set("Referrer-Policy", "no-referrer")
		switch request.URL.Path {
		case "/lan":
			lan.control(response, request, identity)
		case "/sessions":
			app.panelSessions(response, request, identity, control)
		case "/identity":
			response.Header().Set("X-GCRP-Instance", identity.Instance)
			response.Header().Set("X-GCRP-PID", strconv.Itoa(identity.PID))
			response.WriteHeader(http.StatusNoContent)
		case "/open":
			mu.Lock()
			dashboard := current.URL
			mu.Unlock()
			if !dashboardResponsive(request.Context(), dashboard) {
				dashboard = "/"
			}
			http.Redirect(response, request, dashboard, http.StatusSeeOther)
		case "/", "/status":
			mu.Lock()
			state := current
			mu.Unlock()
			if state.URL != "" {
				state.LAN = lan.update("", "")
				state.LANCheck = request.URL.Query().Get("network") == "check"
			}
			if state.URL != "" && !dashboardResponsive(request.Context(), state.URL) {
				state.URL = ""
				state.Stage = "Локальная панель временно не отвечает"
				state.PanelUnavailable = true
			}
			state.OtherSessions = app.otherSessions(request.Context())
			response.Header().Set("Content-Type", "text/html; charset=utf-8")
			startPage.Execute(response, state)
		case "/retry", "/stop":
			request.Body = http.MaxBytesReader(response, request.Body, 2048)
			if !validControl(request, control) {
				http.Error(response, "Forbidden", http.StatusForbidden)
				return
			}
			if request.URL.Path == "/stop" {
				cancel()
				state := status{Version: version, Closing: true, Stage: "Сеанс завершается"}
				select {
				case <-finished:
					state.Stage = "Сеанс завершён"
				case <-time.After(2 * time.Second):
				}
				state.OtherSessions = app.otherSessions(request.Context())
				response.Header().Set("Content-Type", "text/html; charset=utf-8")
				startPage.Execute(response, state)
				return
			}
			mu.Lock()
			if current.Error != "" {
				current.Step, current.Stage, current.Error = 0, launchStep(0).label(), ""
				retry <- struct{}{}
			}
			mu.Unlock()
			http.Redirect(response, request, "/", http.StatusSeeOther)
		default:
			http.NotFound(response, request)
		}
	})
	// Browsers can preconnect an extra socket and send no request. Let it
	// expire before the graceful shutdown deadline, even on an immediate exit.
	server := &http.Server{Handler: handler, ReadHeaderTimeout: time.Second, ReadTimeout: 3 * time.Second}
	go server.Serve(listener)
	defer server.Close()
	if err := app.writeSession(identity); err != nil {
		return err
	}
	defer os.Remove(app.sessionPath())
	fmt.Println("GCRP launcher:", identity.URL)
	go func() {
		defer close(finished)
		for {
			err := app.start(ctx, identity, change, func(dashboard string) {
				lan.ready(dashboard)
				mu.Lock()
				current.Stage, current.URL = "GCRP запущен", dashboard
				mu.Unlock()
				fmt.Println("GCRP dashboard:", dashboard)
			})
			lan.close()
			if ctx.Err() != nil {
				return
			}
			mu.Lock()
			current.URL, current.Error = "", current.Step.failure()
			mu.Unlock()
			fmt.Fprintln(app.log, err)
			select {
			case <-ctx.Done():
				return
			case <-retry:
				fmt.Fprintln(app.log, "Повтор запуска")
			}
		}
	}()
	if browser {
		if err := browse(ctx, identity.URL); err != nil {
			fmt.Fprintln(app.log, "Browser:", err)
		}
	}
	<-ctx.Done()
	shutdown, release := context.WithTimeout(context.Background(), 5*time.Second)
	defer release()
	err = server.Shutdown(shutdown)
	select {
	case <-finished:
	case <-shutdown.Done():
	}
	return err
}

func (app *application) writeSession(identity session) error {
	output, err := os.CreateTemp(app.sessionDir(), ".session-*.json")
	if err != nil {
		return err
	}
	defer os.Remove(output.Name())
	encodeErr := json.NewEncoder(output).Encode(identity)
	if err := errors.Join(encodeErr, output.Close()); err != nil {
		return err
	}
	return os.Rename(output.Name(), app.sessionPath())
}

func writeLauncherError(root string, err error) {
	file, openErr := os.OpenFile(filepath.Join(root, "launcher.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
	if openErr == nil {
		defer file.Close()
		fmt.Fprintf(file, "%s %s\n", time.Now().Format(time.RFC3339), err)
	}
}
