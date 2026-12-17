package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
)

func shutdownSignals() []os.Signal { return []os.Signal{os.Interrupt, syscall.SIGTERM} }

func lockFile(path string) (*os.File, error) {
	name, err := syscall.UTF16PtrFromString(path)
	if err != nil {
		return nil, err
	}
	handle, err := syscall.CreateFile(name, syscall.GENERIC_READ|syscall.GENERIC_WRITE, 0, nil,
		syscall.OPEN_ALWAYS, syscall.FILE_ATTRIBUTE_NORMAL, 0)
	if err != nil {
		if errors.Is(err, syscall.Errno(32)) {
			return nil, errBusy
		}
		return nil, err
	}
	return os.NewFile(uintptr(handle), path), nil
}

func openBrowser(ctx context.Context, url string) error {
	cmd := exec.CommandContext(ctx, "rundll32.exe", "url.dll,FileProtocolHandler", url)
	hideConsole(cmd)
	return cmd.Run()
}

func hideConsole(cmd *exec.Cmd) {
	const createNoWindow = 0x08000000
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: createNoWindow}
}

func detachLauncher(_ string) (bool, error) {
	const detachedProcess = 0x00000008
	const createNewProcessGroup = 0x00000200
	const createBreakawayFromJob = 0x01000000
	executable, err := os.Executable()
	if err != nil {
		return false, err
	}
	start := func(flags uint32) error {
		cmd := exec.Command(executable, "--background")
		cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: flags}
		if err := cmd.Start(); err != nil {
			return err
		}
		_ = cmd.Process.Release()
		return nil
	}
	flags := uint32(detachedProcess | createNewProcessGroup)
	err = start(flags | createBreakawayFromJob)
	if errors.Is(err, syscall.ERROR_ACCESS_DENIED) {
		// Managed jobs can disallow breakaway. The separate process still
		// has no attachment to the launching terminal's console.
		err = start(flags)
	}
	return err == nil, err
}

func pythonCandidates() [][]string {
	return [][]string{{"py.exe", "-3.11-64"}, {"py.exe", "-3.11"},
		{filepath.Join(os.Getenv("LOCALAPPDATA"), "Programs", "Python", "Python311", "python.exe")}, {"python.exe"}}
}

func installLauncher(ctx context.Context, root, version string) error {
	executable, err := os.Executable()
	if err != nil {
		return err
	}
	target := filepath.Join(root, "versions", version, "GCRP.exe")
	if strings.EqualFold(executable, target) {
		return nil
	}
	if _, err := os.Stat(target); os.IsNotExist(err) {
		if err := copyExecutable(executable, target); err != nil {
			return err
		}
	} else if err != nil {
		return err
	}
	shortcut := `[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); $ErrorActionPreference='Stop'; $programs=[Environment]::GetFolderPath('Programs'); $target=$env:GCRP_SHORTCUT_TARGET; $shell=New-Object -ComObject WScript.Shell; $link=$shell.CreateShortcut((Join-Path $programs 'GCRP.lnk')); $link.TargetPath=$target; $link.WorkingDirectory=(Split-Path $target); $link.Description='Gaia DR4 Globular Cluster Research Platform'; $link.Save()`
	command := exec.CommandContext(ctx, "powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", shortcut)
	hideConsole(command)
	command.Env = append(os.Environ(), "GCRP_SHORTCUT_TARGET="+target)
	if output, err := command.CombinedOutput(); err != nil {
		return fmt.Errorf("не удалось создать ярлык в Пуск: %w (%s)", err, strings.TrimSpace(strings.ToValidUTF8(string(output), "\uFFFD")))
	}
	return nil
}

func copyExecutable(source, target string) error {
	input, err := os.Open(source)
	if err != nil {
		return err
	}
	defer input.Close()
	output, err := os.CreateTemp(filepath.Dir(target), ".gcrp-install-*.exe")
	if err != nil {
		return err
	}
	defer os.Remove(output.Name())
	_, copyErr := io.Copy(output, input)
	if err := errors.Join(copyErr, output.Close()); err != nil {
		return err
	}
	return os.Rename(output.Name(), target)
}
