// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package installer

import (
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"

	"echo-desktop-agent/internal/config"
)

const (
	regRunPath         = `Software\Microsoft\Windows\CurrentVersion\Run`
	regRunValueName    = "EchoDesktopAgent"
	regUninstallPath   = `Software\Microsoft\Windows\CurrentVersion\Uninstall\EchoDesktopAgent`
	regProtocolPath    = `Software\Classes\` + config.PairURIScheme
	regProtocolCmdPath = regProtocolPath + `\shell\open\command`

	mbYesNo        = 0x00000004
	mbIconQuestion = 0x00000020
	mbDefButton2   = 0x00000100
	mbTopMost      = 0x00040000
	idYes          = 6
)

var (
	modUser32       = syscall.NewLazyDLL("user32.dll")
	procMessageBoxW = modUser32.NewProc("MessageBoxW")
)

// ConfirmInstallDialog affiche une boîte de dialogue Windows native demandant confirmation avant installation ou mise à jour.
func ConfirmInstallDialog(isUpgrade bool, installDir, version string) bool {
	var title, text string
	if isUpgrade {
		title = "ECHO Desktop Agent — Update"
		text = fmt.Sprintf(
			"ECHO Desktop Agent is already installed in:\n%s\n\nUpdate to v%s now? Any running instance will be restarted automatically.",
			installDir,
			version,
		)
	} else {
		title = "ECHO Desktop Agent — Setup"
		text = fmt.Sprintf(
			"Install ECHO Desktop Agent (v%s) to:\n%s\n\nThis enables background system tray integration and Windows startup launch. Continue?",
			version,
			installDir,
		)
	}
	titlePtr, err := windows.UTF16PtrFromString(title)
	if err != nil {
		return false
	}
	textPtr, err := windows.UTF16PtrFromString(text)
	if err != nil {
		return false
	}
	flags := uintptr(mbYesNo | mbIconQuestion | mbTopMost)
	_ = mbDefButton2
	ret, _, _ := procMessageBoxW.Call(
		0,
		uintptr(unsafe.Pointer(textPtr)),
		uintptr(unsafe.Pointer(titlePtr)),
		flags,
	)
	return ret == idYes
}

// CleanupOldBinary supprime les éventuels binaires .old* résiduels d'une mise à jour précédente.
func CleanupOldBinary() {
	matches, err := filepath.Glob(config.InstalledExePath() + ".old*")
	if err != nil {
		return
	}
	for _, p := range matches {
		_ = os.Remove(p)
	}
}

// KillPreviousInstances demande l'arrêt gracieux de l'instance active puis termine tout processus résiduel de l'agent.
func KillPreviousInstances() {
	if SendQuitToRunningInstance() {
		time.Sleep(300 * time.Millisecond)
	}

	snap, err := windows.CreateToolhelp32Snapshot(windows.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return
	}
	defer func() { _ = windows.CloseHandle(snap) }()

	var pe windows.ProcessEntry32
	pe.Size = uint32(unsafe.Sizeof(pe))
	if err := windows.Process32First(snap, &pe); err != nil {
		return
	}

	selfPID := uint32(os.Getpid())
	installedLower := strings.ToLower(config.InstalledExeName)

	for {
		if pe.ProcessID != 0 && pe.ProcessID != selfPID {
			exeName := strings.ToLower(windows.UTF16ToString(pe.ExeFile[:]))
			if exeName == installedLower || strings.HasPrefix(exeName, installedLower+".old") {
				if h, err := windows.OpenProcess(windows.PROCESS_TERMINATE|windows.SYNCHRONIZE, false, pe.ProcessID); err == nil {
					_ = windows.TerminateProcess(h, 0)
					_, _ = windows.WaitForSingleObject(h, 1500)
					_ = windows.CloseHandle(h)
				}
			}
		}
		if err := windows.Process32Next(snap, &pe); err != nil {
			break
		}
	}
}

func normalizeWinPath(p string) string {
	cleaned := filepath.Clean(p)
	if abs, err := filepath.Abs(cleaned); err == nil {
		cleaned = abs
	}
	if resolved, err := filepath.EvalSymlinks(cleaned); err == nil {
		cleaned = resolved
	}
	return strings.ToLower(cleaned)
}

// IsRunningFromInstallDir indique si l'exécutable courant tourne depuis le dossier d'installation officiel.
func IsRunningFromInstallDir() bool {
	selfExe, err := os.Executable()
	if err != nil || selfExe == "" {
		return false
	}
	return normalizeWinPath(selfExe) == normalizeWinPath(config.InstalledExePath())
}

func copyFileAtomic(src, dst string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()

	tmp := fmt.Sprintf("%s.tmp.%d", dst, os.Getpid())
	out, err := os.OpenFile(tmp, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o755)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		_ = out.Close()
		_ = os.Remove(tmp)
		return err
	}
	if err := out.Close(); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	if err := os.Rename(tmp, dst); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return nil
}

func startMenuShortcutPath() string {
	appData := os.Getenv("APPDATA")
	if appData == "" {
		return ""
	}
	return filepath.Join(appData, "Microsoft", "Windows", "Start Menu", "Programs", "ECHO Desktop Agent.lnk")
}

func createStartMenuShortcutBestEffort(targetExe, workDir string) {
	lnk := startMenuShortcutPath()
	if lnk == "" {
		return
	}
	_ = os.MkdirAll(filepath.Dir(lnk), 0o755)
	esc := func(s string) string { return strings.ReplaceAll(s, "'", "''") }
	psCmd := fmt.Sprintf(
		"$ws = New-Object -ComObject WScript.Shell; "+
			"$s = $ws.CreateShortcut('%s'); "+
			"$s.TargetPath = '%s'; "+
			"$s.WorkingDirectory = '%s'; "+
			"$s.IconLocation = '%s,0'; "+
			"$s.Save()",
		esc(lnk), esc(targetExe), esc(workDir), esc(targetExe),
	)
	cmd := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", psCmd)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	_ = cmd.Run()
}

// InstallSelf copie l'agent dans %LOCALAPPDATA%\ECHO\DesktopAgent et enregistre protocole/désinstallation/Run.
func InstallSelf(autoStart bool) (string, error) {
	installDir := config.InstallDir()
	if err := os.MkdirAll(installDir, 0o755); err != nil {
		return "", err
	}

	installedExe := config.InstalledExePath()
	selfExe, err := os.Executable()
	if err != nil {
		return "", err
	}

	if normalizeWinPath(selfExe) != normalizeWinPath(installedExe) {
		KillPreviousInstances()
		if err := copyFileAtomic(selfExe, installedExe); err != nil {
			oldExe := fmt.Sprintf("%s.old.%d", installedExe, os.Getpid())
			_ = os.Rename(installedExe, oldExe)
			if retryErr := copyFileAtomic(selfExe, installedExe); retryErr != nil {
				return "", fmt.Errorf("failed to copy executable to %s: %w", installedExe, retryErr)
			}
		}
	}

	// 1. Protocole URL echo-desktop://
	protoKey, _, err := registry.CreateKey(registry.CURRENT_USER, regProtocolPath, registry.SET_VALUE)
	if err != nil {
		return "", fmt.Errorf("failed to register protocol key: %w", err)
	}
	_ = protoKey.SetStringValue("", "URL:ECHO Desktop Protocol")
	_ = protoKey.SetStringValue("URL Protocol", "")
	_ = protoKey.Close()

	cmdKey, _, err := registry.CreateKey(registry.CURRENT_USER, regProtocolCmdPath, registry.SET_VALUE)
	if err != nil {
		return "", fmt.Errorf("failed to register protocol command key: %w", err)
	}
	_ = cmdKey.SetStringValue("", fmt.Sprintf("\"%s\" --pair \"%%1\"", installedExe))
	_ = cmdKey.Close()

	// 2. Entrée Programmes et fonctionnalités (HKCU Uninstall)
	uninstKey, _, err := registry.CreateKey(registry.CURRENT_USER, regUninstallPath, registry.SET_VALUE)
	if err != nil {
		return "", fmt.Errorf("failed to register uninstall key: %w", err)
	}
	_ = uninstKey.SetStringValue("DisplayName", "ECHO Desktop Agent")
	_ = uninstKey.SetStringValue("DisplayVersion", config.AgentVersion)
	_ = uninstKey.SetStringValue("Publisher", "ECHO Framework")
	_ = uninstKey.SetStringValue("InstallLocation", installDir)
	_ = uninstKey.SetStringValue("UninstallString", fmt.Sprintf("\"%s\" --uninstall", installedExe))
	_ = uninstKey.SetStringValue("DisplayIcon", installedExe)
	_ = uninstKey.SetDWordValue("NoModify", 1)
	_ = uninstKey.SetDWordValue("NoRepair", 1)
	_ = uninstKey.Close()

	// 3. Démarrage automatique utilisateur
	if err := SetAutoStart(autoStart); err != nil {
		return "", fmt.Errorf("failed to register auto-start key: %w", err)
	}

	createStartMenuShortcutBestEffort(installedExe, installDir)
	return installedExe, nil
}

// SetAutoStart active ou désactive le lancement automatique à l'ouverture de session Windows.
func SetAutoStart(enabled bool) error {
	if enabled {
		k, _, err := registry.CreateKey(registry.CURRENT_USER, regRunPath, registry.SET_VALUE)
		if err != nil {
			return err
		}
		defer k.Close()
		return k.SetStringValue(regRunValueName, fmt.Sprintf("\"%s\"", config.InstalledExePath()))
	}

	k, err := registry.OpenKey(registry.CURRENT_USER, regRunPath, registry.SET_VALUE)
	if err != nil {
		if errors.Is(err, registry.ErrNotExist) {
			return nil
		}
		return err
	}
	defer k.Close()
	if err := k.DeleteValue(regRunValueName); err != nil && !errors.Is(err, registry.ErrNotExist) {
		return err
	}
	return nil
}

// IsAutoStartEnabled indique si l'entrée HKCU Run est présente.
func IsAutoStartEnabled() bool {
	k, err := registry.OpenKey(registry.CURRENT_USER, regRunPath, registry.QUERY_VALUE)
	if err != nil {
		return false
	}
	defer k.Close()
	val, _, err := k.GetStringValue(regRunValueName)
	return err == nil && strings.TrimSpace(val) != ""
}

func deleteRegKeyIgnoreMissing(path string) {
	err := registry.DeleteKey(registry.CURRENT_USER, path)
	if err != nil && !errors.Is(err, registry.ErrNotExist) {
		_ = err
	}
}

func uninstallCore() error {
	_ = SetAutoStart(false)
	deleteRegKeyIgnoreMissing(regUninstallPath)
	deleteRegKeyIgnoreMissing(regProtocolCmdPath)
	deleteRegKeyIgnoreMissing(regProtocolPath + `\shell\open`)
	deleteRegKeyIgnoreMissing(regProtocolPath + `\shell`)
	deleteRegKeyIgnoreMissing(regProtocolPath)

	if lnk := startMenuShortcutPath(); lnk != "" {
		_ = os.Remove(lnk)
	}
	_ = os.Remove(config.CredentialsPath())
	_ = os.Remove(config.IPCFilePath())
	_ = os.Remove(config.FFmpegPath())
	_ = os.Remove(config.FFmpegSHA256Path())
	_ = os.Remove(config.SettingsFilePath())

	installDir := config.InstallDir()
	cmdLine := fmt.Sprintf(`ping -n 4 127.0.0.1 >NUL & rmdir /S /Q "%s"`, installDir)
	cmd := exec.Command("cmd.exe", "/C", cmdLine)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	return cmd.Start()
}

// UninstallSelf arrête l'instance active, purge les clés registre/fichiers et planifie la suppression du dossier.
func UninstallSelf() error {
	KillPreviousInstances()
	return uninstallCore()
}

// UninstallFromRunningInstance purge les clés registre/fichiers et planifie la suppression du dossier depuis l'instance active.
func UninstallFromRunningInstance() error {
	return uninstallCore()
}

// ApplySelfUpdate remplace l'exécutable installé en cours d'exécution via renommage .old et relance la nouvelle version.
func ApplySelfUpdate(newExePath, newVersion string) error {
	installedExe := config.InstalledExePath()
	oldExe := fmt.Sprintf("%s.old.%d", installedExe, os.Getpid())

	if err := os.Rename(installedExe, oldExe); err != nil {
		_ = os.Remove(newExePath)
		return fmt.Errorf("failed to backup running executable: %w", err)
	}
	if err := os.Rename(newExePath, installedExe); err != nil {
		_ = os.Rename(oldExe, installedExe)
		_ = os.Remove(newExePath)
		return fmt.Errorf("failed to activate updated executable: %w", err)
	}

	if ver := strings.TrimSpace(newVersion); ver != "" {
		if k, err := registry.OpenKey(registry.CURRENT_USER, regUninstallPath, registry.SET_VALUE); err == nil {
			_ = k.SetStringValue("DisplayVersion", ver)
			_ = k.Close()
		}
	}

	if err := exec.Command(installedExe).Start(); err != nil {
		return fmt.Errorf("failed to start updated agent: %w", err)
	}
	return nil
}
