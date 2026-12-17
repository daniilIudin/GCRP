package main

import (
	"context"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
)

func shutdownSignals() []os.Signal { return []os.Signal{os.Interrupt, syscall.SIGTERM} }

func lockFile(path string) (*os.File, error) {
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	err = syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
	if err != nil {
		file.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, errBusy
		}
		return nil, err
	}
	return file, nil
}

func openBrowser(ctx context.Context, url string) error {
	return exec.CommandContext(ctx, "/usr/bin/open", url).Run()
}

func pythonCandidates() [][]string {
	return [][]string{{"/Library/Frameworks/Python.framework/Versions/3.11/bin/python3.11"},
		{"/opt/homebrew/bin/python3.11"}, {"/usr/local/bin/python3.11"}, {"python3.11"}}
}

func installLauncher(context.Context, string, string) error { return nil }

func detachLauncher(root string) (bool, error) {
	// Keep the worker outside the app bundle so Launch Services opens the
	// Cocoa launcher when the user clicks the GCRP icon again.
	executable, err := os.Executable()
	if err != nil {
		return false, err
	}
	controller := executable
	if filepath.Base(filepath.Dir(executable)) == "Helpers" && filepath.Base(executable) == "GCRPController" {
		directory := filepath.Join(root, "controllers", version)
		if err := os.MkdirAll(directory, 0700); err != nil {
			return false, err
		}
		controller = filepath.Join(directory, "GCRPController")
		if err := retainController(executable, controller); err != nil {
			return false, err
		}
	}
	command := exec.Command(controller, "--background")
	command.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	if err := command.Start(); err != nil {
		return false, err
	}
	_ = command.Process.Release()
	return true, nil
}

func retainController(source, target string) error {
	if _, err := os.Stat(target); err == nil || !errors.Is(err, os.ErrNotExist) {
		return err
	}
	original, err := os.Open(source)
	if err != nil {
		return err
	}
	defer original.Close()
	staged, err := os.CreateTemp(filepath.Dir(target), ".gcrp-controller-*")
	if err != nil {
		return err
	}
	defer os.Remove(staged.Name())
	_, copyErr := io.Copy(staged, original)
	if err := errors.Join(copyErr, staged.Chmod(0700), staged.Close()); err != nil {
		return err
	}
	return os.Rename(staged.Name(), target)
}

func hideConsole(*exec.Cmd) {}
