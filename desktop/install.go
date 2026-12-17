package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
	"unicode/utf8"
)

const socksWheel = "PySocks-1.7.1-py3-none-any.whl"
const socksSHA256 = "2725bd0a9925919b9b51739eea5f9e2bae91e83288108a9ad338b2e3a4435ee5"

func requirementsHash(directory string) (string, error) {
	contents, err := os.ReadFile(filepath.Join(directory, "requirements.lock.txt"))
	if err != nil {
		return "", err
	}
	return fmt.Sprintf("%x", sha256.Sum256(contents)), nil
}

func (app *application) environmentPath(hash string) string {
	return filepath.Join(app.root, "environments", "py311-"+runtime.GOOS+"-"+runtime.GOARCH+"-"+hash)
}

func usableEnvironment(ctx context.Context, environment string) bool {
	python := environmentPython(environment)
	if _, err := os.Stat(python); err != nil {
		return false
	}
	probe, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	command := exec.CommandContext(probe, python, "-I", "-c", `
import importlib.util, sys
assert sys.version_info[:2] == (3, 11) and sys.prefix != sys.base_prefix
modules = 'astropy docx hdbscan numpy pandas pyarrow reportlab scipy sklearn streamlit'.split()
assert all(importlib.util.find_spec(module) is not None for module in modules)
`)
	command.Env = pythonEnvironment()
	hideConsole(command)
	return command.Run() == nil
}

func (app *application) findEnvironment(ctx context.Context) error {
	app.environment = ""
	hash, err := requirementsHash(app.app)
	if err != nil {
		return err
	}
	shared := app.environmentPath(hash)
	if marker, err := os.ReadFile(filepath.Join(shared, ".dependencies-ready")); err == nil && string(marker) == hash && usableEnvironment(ctx, shared) {
		app.environment = shared
		return nil
	}

	// Old releases recorded the lock file and the install marker next to the venv.
	// Reuse it at its original path: Python venvs can have absolute paths in scripts.
	versions := filepath.Join(app.root, "versions")
	entries, err := os.ReadDir(versions)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	for _, entry := range entries {
		if !entry.IsDir() {
			continue
		}
		directory := filepath.Join(versions, entry.Name())
		marker, err := os.ReadFile(filepath.Join(directory, ".dependencies-ready"))
		if err != nil || strings.TrimSpace(string(marker)) != entry.Name() {
			continue
		}
		previousHash, err := requirementsHash(directory)
		if err != nil || previousHash != hash {
			continue
		}
		environment := filepath.Join(directory, ".venv")
		if usableEnvironment(ctx, environment) {
			app.environment = environment
			return nil
		}
	}
	return ctx.Err()
}

func (app *application) prepareEnvironment(ctx context.Context, interpreter string) error {
	probe := app.pythonCommand(ctx, "-c", "import pip; print(pip.__version__)")
	if app.runLogged(probe) == nil {
		return nil
	}
	create := exec.CommandContext(ctx, interpreter, "-m", "venv", "--clear", app.environment)
	hideConsole(create)
	create.Env = pythonEnvironment()
	if err := app.runLogged(create); err != nil {
		return fmt.Errorf("не удалось создать окружение Python: %w", err)
	}
	return nil
}

func (app *application) pipInstall(ctx context.Context, arguments ...string) error {
	options := []string{"-m", "pip", "--isolated", "install", "--disable-pip-version-check", "--no-input", "--progress-bar", "off"}
	command := app.pythonCommand(ctx, append(options, arguments...)...)
	// pip and preflight see the same effective proxy environment and system
	// preferences. A pip config file cannot silently change the index/proxy.
	command.Env = append(command.Env, "PIP_CONFIG_FILE="+strings.ToLower(os.DevNull))
	return app.runLogged(command)
}

func (app *application) preflightPyPI(ctx context.Context) error {
	path := filepath.Join(app.app, "vendor", socksWheel)
	data, err := os.ReadFile(path)
	if err != nil {
		return fmt.Errorf("не удалось открыть встроенный пакет PySocks: %w", err)
	}
	digest := sha256.Sum256(data)
	if hex.EncodeToString(digest[:]) != socksSHA256 {
		return errors.New("контрольная сумма встроенного PySocks не совпадает")
	}
	// Local install requires no socks support and makes no network requests.
	if err := app.pipInstall(ctx, "--no-index", "--no-deps", path); err != nil {
		return fmt.Errorf("не удалось установить встроенный пакет PySocks: %w", err)
	}
	check, cancel := context.WithTimeout(ctx, 40*time.Second)
	defer cancel()
	command := app.pythonCommand(check, "-c", socksPreflight)
	if err := app.runLogged(command); err != nil {
		return fmt.Errorf("проверка подключения к PyPI завершилась ошибкой: %w", err)
	}
	return nil
}

type utf8Log struct {
	output  io.Writer
	pending []byte
}

func (writer *utf8Log) Write(data []byte) (int, error) {
	buffer := append(writer.pending, data...)
	full := len(buffer)
	for start := max(0, len(buffer)-utf8.UTFMax+1); start < len(buffer); start++ {
		if utf8.RuneStart(buffer[start]) && !utf8.FullRune(buffer[start:]) {
			full = start
			break
		}
	}
	_, err := writer.output.Write(bytes.ToValidUTF8(buffer[:full], []byte("\uFFFD")))
	writer.pending = append([]byte(nil), buffer[full:]...)
	return len(data), err
}

func (writer *utf8Log) flush() {
	if len(writer.pending) > 0 {
		writer.output.Write(bytes.ToValidUTF8(writer.pending, []byte("\uFFFD")))
		writer.pending = nil
	}
}

func (app *application) commandLog(command *exec.Cmd) *utf8Log {
	log := &utf8Log{output: app.log}
	command.Stdout, command.Stderr = log, log
	command.WaitDelay = 2 * time.Second
	return log
}

func (app *application) runLogged(command *exec.Cmd) error {
	log := app.commandLog(command)
	defer log.flush()
	return command.Run()
}

// Match the proxy selection pip's vendored Requests uses at runtime.
// On Windows urllib reads the enabled Internet Settings proxy when the
// process environment does not supply one, including SOCKS-only settings.
// Never log proxy URLs, which can carry credentials.
//
//go:embed proxy_preflight.py
var socksPreflight string
