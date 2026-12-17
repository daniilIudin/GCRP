package main

import (
	"archive/zip"
	"bytes"
	"context"
	_ "embed"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"time"
)

//go:embed payload.zip
var payload []byte

var version = "1.1.1"

type application struct {
	root, app, data, logPath string
	environment              string
	log                      *os.File
}

func main() {
	if err := execute(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, "GCRP:", err)
		os.Exit(1)
	}
}

func execute(arguments []string) error {
	if slices.Contains(arguments, "--version") {
		fmt.Println("GCRP", version, runtime.GOOS, runtime.GOARCH)
		return nil
	}
	root, err := defaultRoot()
	if err != nil {
		return err
	}
	if override := os.Getenv("GCRP_DESKTOP_HOME"); override != "" {
		root, err = filepath.Abs(override)
		if err != nil {
			return err
		}
	}
	application := application{root: root, app: filepath.Join(root, "versions", version),
		data: filepath.Join(root, "data")}
	application.logPath = filepath.Join(application.sessionDir(), "startup.log")
	if err := os.MkdirAll(root, 0700); err != nil {
		return err
	}
	ctx, cancel := signal.NotifyContext(context.Background(), shutdownSignals()...)
	defer cancel()
	if len(arguments) > 0 && arguments[0] == "--cli" {
		return application.runCLI(ctx, arguments[1:])
	}
	browser := !slices.Contains(arguments, "--no-browser")
	installOnly := slices.Contains(arguments, "--install-only")
	if browser && !installOnly && !slices.Contains(arguments, "--background") {
		if address := application.liveURL(ctx); address != "" {
			return browse(ctx, address+"/open")
		}
		if detached, err := detachLauncher(root); detached || err != nil {
			if err != nil {
				writeLauncherError(root, err)
			}
			return err
		}
	}
	if slices.Contains(arguments, "--background") {
		if err := application.run(ctx, browser, installOnly); err != nil {
			writeLauncherError(application.root, err)
			return err
		}
		return nil
	}
	return application.run(ctx, browser, installOnly)
}

func defaultRoot() (string, error) {
	if runtime.GOOS == "windows" {
		if local := os.Getenv("LOCALAPPDATA"); local != "" {
			return filepath.Join(local, "GCRP"), nil
		}
	}
	base, err := os.UserConfigDir()
	return filepath.Join(base, "GCRP"), err
}

func (app *application) start(ctx context.Context, launcher session, change func(launchStep), ready func(string)) error {
	if err := app.prepare(ctx, change); err != nil {
		return err
	}
	change(stepDashboard)
	portReservation, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	port := portReservation.Addr().(*net.TCPAddr).Port
	portReservation.Close()
	command := app.pythonCommand(ctx, "-m", "streamlit", "run", "src/gcrp/ui.py", "--server.address", "127.0.0.1",
		"--server.headless", "true", "--browser.gatherUsageStats", "false", "--server.port", fmt.Sprint(port))
	command.Env = append(command.Env, "GCRP_LAUNCHER_URL="+launcher.URL, "GCRP_LAUNCHER_INSTANCE="+launcher.Instance, "GCRP_LOCAL_AUTHORITY=127.0.0.1:"+strconv.Itoa(port))
	log := app.commandLog(command)
	if err := command.Start(); err != nil {
		return err
	}
	finished := make(chan error, 1)
	go func() {
		err := command.Wait()
		log.flush()
		finished <- err
	}()
	dashboard := fmt.Sprintf("http://127.0.0.1:%d", port)
	timeout := time.NewTimer(60 * time.Second)
	defer timeout.Stop()
	ticker := time.NewTicker(250 * time.Millisecond)
	defer ticker.Stop()
	for {
		select {
		case err := <-finished:
			return fmt.Errorf("панель завершилась: %v", err)
		case <-ctx.Done():
			<-finished
			return ctx.Err()
		case <-timeout.C:
			command.Process.Kill()
			<-finished
			return errors.New("локальная панель не запустилась за 60 секунд")
		case <-ticker.C:
			response, err := loopbackClient.Get(dashboard + "/_stcore/health")
			if err != nil {
				continue
			}
			response.Body.Close()
			if response.StatusCode != http.StatusOK {
				continue
			}
			ready(dashboard)
			if err := <-finished; ctx.Err() == nil {
				return fmt.Errorf("панель завершилась: %v", err)
			}
			return ctx.Err()
		}
	}
}

func (app *application) prepare(ctx context.Context, change func(launchStep)) error {
	change(stepFiles)
	// The dashboard has its own lifetime. Installs still share the data seed,
	// the Windows shortcut and, when dependencies match, the Python environment.
	for {
		lock, err := lockFile(filepath.Join(app.root, "install.lock"))
		if err == nil {
			defer lock.Close()
			break
		}
		if !errors.Is(err, errBusy) {
			return err
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(250 * time.Millisecond):
		}
	}
	archive, err := zip.NewReader(bytes.NewReader(payload), int64(len(payload)))
	if err != nil {
		return err
	}
	if err := extractOnce(archive, "app/", app.app); err != nil {
		return err
	}
	if err := extractOnce(archive, "seed/", app.data); err != nil {
		return err
	}
	if err := installLauncher(ctx, app.root, version); err != nil {
		return err
	}
	if err := app.findEnvironment(ctx); err != nil {
		return err
	}
	if app.environment != "" {
		fmt.Fprintln(app.log, "Используется готовое окружение Python.")
		return nil
	}
	dependencyHash, err := requirementsHash(app.app)
	if err != nil {
		return err
	}
	app.environment = app.environmentPath(dependencyHash)
	change(stepPython)
	interpreter, err := findPython(ctx)
	if err != nil {
		return err
	}
	change(stepEnvironment)
	if err := app.prepareEnvironment(ctx, interpreter); err != nil {
		return err
	}
	change(stepProxy)
	if err := app.preflightPyPI(ctx); err != nil {
		return err
	}
	change(stepPackages)
	if err := app.pipInstall(ctx, "--index-url", "https://pypi.org/simple", "--only-binary=:all:", "--retries", "3", "-r", "requirements.lock.txt"); err != nil {
		return fmt.Errorf("не удалось установить библиотеки: %w", err)
	}
	change(stepVerification)
	check := app.pythonCommand(ctx, "-c", "import astropy, docx, hdbscan, numpy, pandas, pyarrow, reportlab, scipy, sklearn, streamlit, gcrp")
	if err := app.runLogged(check); err != nil {
		return fmt.Errorf("библиотеки установлены, но проверка импорта завершилась ошибкой: %w", err)
	}
	return os.WriteFile(filepath.Join(app.environment, ".dependencies-ready"), []byte(dependencyHash), 0600)
}

func (app *application) python() string {
	return environmentPython(app.environment)
}

func environmentPython(environment string) string {
	if runtime.GOOS == "windows" {
		return filepath.Join(environment, "Scripts", "python.exe")
	}
	return filepath.Join(environment, "bin", "python")
}

func (app *application) pythonCommand(ctx context.Context, arguments ...string) *exec.Cmd {
	command := exec.CommandContext(ctx, app.python(), arguments...)
	hideConsole(command)
	command.Dir = app.app
	command.Env = append(pythonEnvironment(), "PYTHONPATH="+filepath.Join(app.app, "src"),
		"GCRP_DATA_DIR="+app.data, "OMP_NUM_THREADS=2", "OPENBLAS_NUM_THREADS=2", "LOKY_MAX_CPU_COUNT=2")
	return command
}

func pythonEnvironment() []string {
	return append(os.Environ(), "PYTHONUTF8=1", "PYTHONIOENCODING=utf-8:backslashreplace", "PYTHONUNBUFFERED=1")
}

func (app *application) runCLI(ctx context.Context, arguments []string) error {
	if err := app.findEnvironment(ctx); err != nil || app.environment == "" {
		return errors.New("откройте GCRP и дождитесь установки библиотек перед запуском командной строки")
	}
	command := app.pythonCommand(ctx, append([]string{"-m", "gcrp.cli"}, arguments...)...)
	command.SysProcAttr = nil
	command.Stdin, command.Stdout, command.Stderr = os.Stdin, os.Stdout, os.Stderr
	return command.Run()
}

func findPython(ctx context.Context) (string, error) {
	candidates := pythonCandidates()
	if configured := os.Getenv("GCRP_PYTHON"); configured != "" {
		candidates = append([][]string{{configured}}, candidates...)
	}
	for _, candidate := range candidates {
		probe, done := context.WithTimeout(ctx, 12*time.Second)
		check := "import platform, sys, venv, ensurepip; assert sys.version_info[:2] == (3, 11); "
		if runtime.GOARCH == "arm64" {
			check += "assert platform.machine().lower() in ('arm64', 'aarch64'); "
		} else {
			check += "assert platform.machine().lower() in ('amd64', 'x86_64'); "
		}
		command := exec.CommandContext(probe, candidate[0], append(candidate[1:], "-c", check+"print(sys.executable)")...)
		hideConsole(command)
		command.Env = pythonEnvironment()
		output, err := command.Output()
		done()
		if err == nil {
			lines := strings.Split(strings.TrimSpace(string(output)), "\n")
			if interpreter := strings.TrimSpace(lines[len(lines)-1]); interpreter != "" {
				return interpreter, nil
			}
		}
	}
	return "", errors.New("требуется CPython 3.11 для этой платформы. Установите его с python.org и снова откройте GCRP")
}

func extractOnce(archive *zip.Reader, prefix, destination string) error {
	if _, err := os.Stat(destination); err == nil {
		return nil
	} else if !os.IsNotExist(err) {
		return err
	}
	parent := filepath.Dir(destination)
	if err := os.MkdirAll(parent, 0700); err != nil {
		return err
	}
	temporary, err := os.MkdirTemp(parent, ".gcrp-stage-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(temporary)
	count := 0
	for _, entry := range archive.File {
		if !strings.HasPrefix(entry.Name, prefix) || entry.FileInfo().IsDir() {
			continue
		}
		name := filepath.FromSlash(strings.TrimPrefix(entry.Name, prefix))
		if !filepath.IsLocal(name) || !entry.Mode().IsRegular() {
			return errors.New("недопустимый путь в пакете GCRP")
		}
		if err := copyEntry(entry, filepath.Join(temporary, name)); err != nil {
			return err
		}
		count++
	}
	if count == 0 {
		return fmt.Errorf("пакет установки не содержит %s", prefix)
	}
	return os.Rename(temporary, destination)
}

func copyEntry(entry *zip.File, destination string) error {
	if err := os.MkdirAll(filepath.Dir(destination), 0700); err != nil {
		return err
	}
	input, err := entry.Open()
	if err != nil {
		return err
	}
	defer input.Close()
	output, err := os.OpenFile(destination, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	_, copyErr := io.Copy(output, input)
	return errors.Join(copyErr, output.Close())
}

var errBusy = errors.New("GCRP already running")
