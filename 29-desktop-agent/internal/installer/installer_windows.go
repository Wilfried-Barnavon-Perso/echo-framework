// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package installer

import (
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"time"
	"unicode/utf16"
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

	mbOK           = 0x00000000
	mbYesNo        = 0x00000004
	mbIconError    = 0x00000010
	mbIconQuestion = 0x00000020
	mbDefButton2   = 0x00000100
	mbTopMost      = 0x00040000
	idYes          = 6

	tdfAllowDialogCancellation = 0x0008
	tdfUseCommandLinks         = 0x0010
	tdcbfCancelButton          = 0x0008
	tdInformationIcon          = 0xFFFD
	tdBtnUser                  = 1001
	tdBtnSystem                = 1002
	taskDialogConfigSize64     = 160
	taskDialogButtonSize64     = 12
)

var (
	modUser32               = syscall.NewLazyDLL("user32.dll")
	procMessageBoxW        = modUser32.NewProc("MessageBoxW")
	modComctl32            = syscall.NewLazyDLL("comctl32.dll")
	procTaskDialogIndirect = modComctl32.NewProc("TaskDialogIndirect")
	modShell32             = syscall.NewLazyDLL("shell32.dll")
	procShellExecuteW      = modShell32.NewProc("ShellExecuteW")
)

// IsElevated indique si le processus courant dispose des privilèges administrateur.
func IsElevated() bool {
	return windows.GetCurrentProcessToken().IsElevated()
}

// CanModifyInstallDir indique si le processus courant peut écrire dans le dossier d'installation actif.
func CanModifyInstallDir() bool {
	if config.ActiveInstallScope() == config.InstallScopeSystem {
		return IsElevated()
	}
	return true
}

// RelaunchElevated relance l'exécutable courant avec élévation UAC ("runas").
func RelaunchElevated(args []string) (cancelled bool, err error) {
	selfExe, err := os.Executable()
	if err != nil || selfExe == "" {
		return false, fmt.Errorf("failed to resolve executable path: %w", err)
	}
	verbPtr, err := windows.UTF16PtrFromString("runas")
	if err != nil {
		return false, err
	}
	filePtr, err := windows.UTF16PtrFromString(selfExe)
	if err != nil {
		return false, err
	}
	escaped := make([]string, 0, len(args))
	for _, a := range args {
		escaped = append(escaped, windows.EscapeArg(a))
	}
	var paramsPtr *uint16
	if len(escaped) > 0 {
		paramsPtr, err = windows.UTF16PtrFromString(strings.Join(escaped, " "))
		if err != nil {
			return false, err
		}
	}
	workDirPtr, err := windows.UTF16PtrFromString(filepath.Dir(selfExe))
	if err != nil {
		return false, err
	}

	ret, _, callErr := procShellExecuteW.Call(
		0,
		uintptr(unsafe.Pointer(verbPtr)),
		uintptr(unsafe.Pointer(filePtr)),
		uintptr(unsafe.Pointer(paramsPtr)),
		uintptr(unsafe.Pointer(workDirPtr)),
		uintptr(windows.SW_SHOWNORMAL),
	)
	if ret <= 32 {
		if errors.Is(callErr, windows.ERROR_CANCELLED) {
			return true, nil
		}
		return false, fmt.Errorf("ShellExecuteW(runas) failed (code=%d): %w", ret, callErr)
	}
	return false, nil
}

func registryRootForScope(scope string) registry.Key {
	if scope == config.InstallScopeSystem {
		return registry.LOCAL_MACHINE
	}
	return registry.CURRENT_USER
}

func isRegularFile(path string) bool {
	st, err := os.Stat(path)
	return err == nil && !st.IsDir()
}

func hasUninstallRegKey(root registry.Key) bool {
	k, err := registry.OpenKey(root, regUninstallPath, registry.QUERY_VALUE)
	if err != nil {
		return false
	}
	_ = k.Close()
	return true
}

// DetectInstalledScope détecte si l'agent est déjà installé en scope système ou utilisateur.
func DetectInstalledScope() string {
	if isRegularFile(config.InstalledExePathForScope(config.InstallScopeSystem)) || hasUninstallRegKey(registry.LOCAL_MACHINE) {
		return config.InstallScopeSystem
	}
	if isRegularFile(config.InstalledExePathForScope(config.InstallScopeUser)) || hasUninstallRegKey(registry.CURRENT_USER) {
		return config.InstallScopeUser
	}
	return ""
}

// RunningInstallScope retourne le scope correspondant à l'exécutable en cours ou une chaîne vide.
func RunningInstallScope() string {
	selfExe, err := os.Executable()
	if err != nil || selfExe == "" {
		return ""
	}
	if scope, ok := config.DetectScopeFromExePath(selfExe); ok {
		return scope
	}
	return ""
}

// IsRunningFromInstallDir indique si l'exécutable courant tourne depuis un dossier d'installation officiel.
func IsRunningFromInstallDir() bool {
	return RunningInstallScope() != ""
}

// ConfirmInstallDialog affiche une boîte de dialogue Windows native demandant confirmation avant installation ou mise à jour.
func ConfirmInstallDialog(isUpgrade bool, installDir, version string) bool {
	var title, text string
	if isUpgrade {
		scopeLabel := config.InstallScopeUser
		if strings.EqualFold(filepath.Clean(installDir), filepath.Clean(config.SystemInstallDir())) {
			scopeLabel = config.InstallScopeSystem
		}
		title = "ECHO Desktop Agent — Update"
		text = fmt.Sprintf(
			"ECHO Desktop Agent (%s) is already installed in:\n%s\n\nUpdate to v%s now? Any running instance will be restarted automatically.",
			scopeLabel,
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

// ShowErrorDialog affiche une boîte de dialogue d'erreur Windows native.
func ShowErrorDialog(title, message string) {
	titPtr, err := windows.UTF16PtrFromString(title)
	if err != nil {
		return
	}
	msgPtr, err := windows.UTF16PtrFromString(message)
	if err != nil {
		return
	}
	_, _, _ = procMessageBoxW.Call(
		0,
		uintptr(unsafe.Pointer(msgPtr)),
		uintptr(unsafe.Pointer(titPtr)),
		uintptr(mbOK|mbIconError|mbTopMost),
	)
}

type taskDialogButtonSpec struct {
	id      int32
	textPtr *uint16
}

// buildTaskDialogConfigBytes encode TASKDIALOGCONFIG + TASKDIALOG_BUTTON en 1-byte packed (CommCtrl.h amd64).
func buildTaskDialogConfigBytes(
	titlePtr, mainInstrPtr, contentPtr *uint16,
	flags, commonButtons uint32,
	buttons []taskDialogButtonSpec,
	defaultButton int32,
) (cfgBuf []byte, buttonsBuf []byte) {
	if len(buttons) > 0 {
		var bb bytes.Buffer
		bb.Grow(len(buttons) * taskDialogButtonSize64)
		for _, btn := range buttons {
			_ = binary.Write(&bb, binary.LittleEndian, btn.id)
			_ = binary.Write(&bb, binary.LittleEndian, uint64(uintptr(unsafe.Pointer(btn.textPtr))))
		}
		buttonsBuf = bb.Bytes()
	}

	var buttonsPtr uint64
	if len(buttonsBuf) > 0 {
		buttonsPtr = uint64(uintptr(unsafe.Pointer(&buttonsBuf[0])))
	}

	var buf bytes.Buffer
	buf.Grow(taskDialogConfigSize64)
	_ = binary.Write(&buf, binary.LittleEndian, uint32(taskDialogConfigSize64)) // cbSize
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))                      // hwndParent
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))                      // hInstance
	_ = binary.Write(&buf, binary.LittleEndian, flags)                          // dwFlags
	_ = binary.Write(&buf, binary.LittleEndian, commonButtons)                  // dwCommonButtons
	_ = binary.Write(&buf, binary.LittleEndian, uint64(uintptr(unsafe.Pointer(titlePtr))))
	_ = binary.Write(&buf, binary.LittleEndian, uint64(tdInformationIcon)) // pszMainIcon
	_ = binary.Write(&buf, binary.LittleEndian, uint64(uintptr(unsafe.Pointer(mainInstrPtr))))
	_ = binary.Write(&buf, binary.LittleEndian, uint64(uintptr(unsafe.Pointer(contentPtr))))
	_ = binary.Write(&buf, binary.LittleEndian, uint32(len(buttons))) // cButtons
	_ = binary.Write(&buf, binary.LittleEndian, buttonsPtr)           // pButtons
	_ = binary.Write(&buf, binary.LittleEndian, defaultButton)        // nDefaultButton
	_ = binary.Write(&buf, binary.LittleEndian, uint32(0))            // cRadioButtons
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))            // pRadioButtons
	_ = binary.Write(&buf, binary.LittleEndian, int32(0))             // nDefaultRadioButton
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))            // pszVerificationText
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))            // pszExpandedInformation
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))            // pszExpandedControlText
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))            // pszCollapsedControlText
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))            // pszFooterIcon
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))            // pszFooter
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))            // pfCallback
	_ = binary.Write(&buf, binary.LittleEndian, uint64(0))            // lpCallbackData
	_ = binary.Write(&buf, binary.LittleEndian, uint32(0))            // cxWidth
	return buf.Bytes(), buttonsBuf
}

func showInstallScopeTaskDialog(version string) (proceed bool, scope string, ok bool) {
	if err := procTaskDialogIndirect.Find(); err != nil {
		return false, "", false
	}

	titlePtr, err := windows.UTF16PtrFromString("ECHO Desktop Agent — Setup")
	if err != nil {
		return false, "", false
	}
	mainInstrPtr, err := windows.UTF16PtrFromString(fmt.Sprintf("Choose installation mode (v%s)", version))
	if err != nil {
		return false, "", false
	}
	contentPtr, err := windows.UTF16PtrFromString(
		"Select where to install ECHO Desktop Agent. Credentials and user preferences are always stored per user.",
	)
	if err != nil {
		return false, "", false
	}
	btnUserPtr, err := windows.UTF16PtrFromString(
		fmt.Sprintf("Install for current user (Recommended)\nInstalls to %s without administrator privileges.", config.UserInstallDir()),
	)
	if err != nil {
		return false, "", false
	}
	btnSystemPtr, err := windows.UTF16PtrFromString(
		fmt.Sprintf("Install for all users (System + Elevated)\nInstalls to %s with UAC prompt and elevated logon task.", config.SystemInstallDir()),
	)
	if err != nil {
		return false, "", false
	}

	buttons := []taskDialogButtonSpec{
		{id: tdBtnUser, textPtr: btnUserPtr},
		{id: tdBtnSystem, textPtr: btnSystemPtr},
	}
	cfgBuf, buttonsBuf := buildTaskDialogConfigBytes(
		titlePtr,
		mainInstrPtr,
		contentPtr,
		tdfUseCommandLinks|tdfAllowDialogCancellation,
		tdcbfCancelButton,
		buttons,
		tdBtnUser,
	)

	var clickedBtn int32
	hr, _, _ := procTaskDialogIndirect.Call(
		uintptr(unsafe.Pointer(&cfgBuf[0])),
		uintptr(unsafe.Pointer(&clickedBtn)),
		0,
		0,
	)
	runtime.KeepAlive(titlePtr)
	runtime.KeepAlive(mainInstrPtr)
	runtime.KeepAlive(contentPtr)
	runtime.KeepAlive(btnUserPtr)
	runtime.KeepAlive(btnSystemPtr)
	runtime.KeepAlive(buttonsBuf)
	runtime.KeepAlive(cfgBuf)

	if hr != 0 {
		return false, "", false
	}
	switch clickedBtn {
	case tdBtnUser:
		return true, config.InstallScopeUser, true
	case tdBtnSystem:
		return true, config.InstallScopeSystem, true
	default:
		return false, "", true
	}
}

// PromptInstallOptions affiche la confirmation de mise à jour ou le sélecteur de scope lors d'une nouvelle installation.
func PromptInstallOptions(existingScope, version string) (proceed bool, scope string) {
	if existingScope != "" {
		norm, ok := config.NormalizeInstallScope(existingScope)
		if !ok {
			norm = config.InstallScopeUser
		}
		return ConfirmInstallDialog(true, config.InstallDirForScope(norm), version), norm
	}
	if ok, chosenScope, dialogOK := showInstallScopeTaskDialog(version); dialogOK {
		return ok, chosenScope
	}
	return ConfirmInstallDialog(false, config.UserInstallDir(), version), config.InstallScopeUser
}

// CleanupOldBinary supprime les éventuels binaires .old* et .new* résiduels d'une mise à jour précédente.
func CleanupOldBinary() {
	base := config.InstalledExePath()
	for _, suffix := range []string{".old*", ".new*"} {
		matches, err := filepath.Glob(base + suffix)
		if err != nil {
			continue
		}
		for _, p := range matches {
			_ = os.Remove(p)
		}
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

func startMenuShortcutPathForScope(scope string) string {
	var base string
	if scope == config.InstallScopeSystem {
		base = os.Getenv("ProgramData")
	} else {
		base = os.Getenv("APPDATA")
	}
	if base == "" {
		return ""
	}
	return filepath.Join(base, "Microsoft", "Windows", "Start Menu", "Programs", "ECHO Desktop Agent.lnk")
}

func createStartMenuShortcutBestEffort(scope, targetExe, workDir string) {
	lnk := startMenuShortcutPathForScope(scope)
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

func deleteRegKeyIgnoreMissing(root registry.Key, path string) {
	err := registry.DeleteKey(root, path)
	if err != nil && !errors.Is(err, registry.ErrNotExist) {
		_ = err
	}
}

func deleteRunValueIgnoreMissing(root registry.Key) {
	k, err := registry.OpenKey(root, regRunPath, registry.SET_VALUE)
	if err != nil {
		return
	}
	defer k.Close()
	_ = k.DeleteValue(regRunValueName)
}

func deleteProtocolAndUninstallKeys(root registry.Key) {
	deleteRegKeyIgnoreMissing(root, regUninstallPath)
	deleteRegKeyIgnoreMissing(root, regProtocolCmdPath)
	deleteRegKeyIgnoreMissing(root, regProtocolPath+`\shell\open`)
	deleteRegKeyIgnoreMissing(root, regProtocolPath+`\shell`)
	deleteRegKeyIgnoreMissing(root, regProtocolPath)
}

func cleanupOtherScopeArtifacts(activeScope string) {
	otherScope := config.InstallScopeUser
	if activeScope == config.InstallScopeUser {
		otherScope = config.InstallScopeSystem
	}
	if otherScope == config.InstallScopeSystem && !IsElevated() {
		return
	}

	otherRoot := registryRootForScope(otherScope)
	if otherScope == config.InstallScopeSystem {
		deleteScheduledTaskBestEffort()
	}
	deleteRunValueIgnoreMissing(otherRoot)
	deleteProtocolAndUninstallKeys(otherRoot)

	if lnk := startMenuShortcutPathForScope(otherScope); lnk != "" {
		_ = os.Remove(lnk)
	}

	// Supprime uniquement les binaires de l'autre scope sans toucher DataDir() (credentials/settings/ipc).
	otherDir := config.InstallDirForScope(otherScope)
	_ = os.Remove(filepath.Join(otherDir, config.InstalledExeName))
	_ = os.Remove(filepath.Join(otherDir, config.FFmpegExeName))
	_ = os.Remove(filepath.Join(otherDir, config.FFmpegSHA256Name))
	if !strings.EqualFold(filepath.Clean(otherDir), filepath.Clean(config.DataDir())) {
		_ = os.Remove(otherDir)
	}
}

// InstallSelf copie l'agent dans le répertoire du scope actif et enregistre protocole/désinstallation/auto-start.
func InstallSelf(autoStart bool) (string, error) {
	return InstallSelfForScope(config.ActiveInstallScope(), autoStart)
}

// InstallSelfForScope installe l'agent pour le scope cible ("user" ou "system").
func InstallSelfForScope(scope string, autoStart bool) (string, error) {
	norm, ok := config.NormalizeInstallScope(scope)
	if !ok {
		norm = config.InstallScopeUser
	}
	config.SetInstallScopeOverride(norm)

	installDir := config.InstallDirForScope(norm)
	if err := os.MkdirAll(installDir, 0o755); err != nil {
		return "", err
	}

	installedExe := config.InstalledExePathForScope(norm)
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

	root := registryRootForScope(norm)

	// 1. Protocole URL echo-desktop://
	protoKey, _, err := registry.CreateKey(root, regProtocolPath, registry.SET_VALUE)
	if err != nil {
		return "", fmt.Errorf("failed to register protocol key: %w", err)
	}
	_ = protoKey.SetStringValue("", "URL:ECHO Desktop Protocol")
	_ = protoKey.SetStringValue("URL Protocol", "")
	_ = protoKey.Close()

	cmdKey, _, err := registry.CreateKey(root, regProtocolCmdPath, registry.SET_VALUE)
	if err != nil {
		return "", fmt.Errorf("failed to register protocol command key: %w", err)
	}
	_ = cmdKey.SetStringValue("", fmt.Sprintf("\"%s\" --pair \"%%1\"", installedExe))
	_ = cmdKey.Close()

	// 2. Entrée Programmes et fonctionnalités (Uninstall)
	uninstKey, _, err := registry.CreateKey(root, regUninstallPath, registry.SET_VALUE)
	if err != nil {
		return "", fmt.Errorf("failed to register uninstall key: %w", err)
	}
	_ = uninstKey.SetStringValue("DisplayName", "ECHO Desktop Agent")
	_ = uninstKey.SetStringValue("DisplayVersion", config.AgentVersion)
	_ = uninstKey.SetStringValue("Publisher", "ECHO Framework")
	_ = uninstKey.SetStringValue("InstallLocation", installDir)
	_ = uninstKey.SetStringValue("UninstallString", fmt.Sprintf("\"%s\" --uninstall --scope=%s", installedExe, norm))
	_ = uninstKey.SetStringValue("DisplayIcon", installedExe)
	_ = uninstKey.SetDWordValue("NoModify", 1)
	_ = uninstKey.SetDWordValue("NoRepair", 1)
	_ = uninstKey.Close()

	// 3. Nettoyage éventuel des reliquats d'un ancien scope
	cleanupOtherScopeArtifacts(norm)

	// 4. Démarrage automatique (HKCU Run en user, Tâche planifiée élevée en system)
	if err := SetAutoStart(autoStart); err != nil {
		return "", fmt.Errorf("failed to register auto-start: %w", err)
	}

	createStartMenuShortcutBestEffort(norm, installedExe, installDir)
	return installedExe, nil
}

func xmlEscapeString(raw string) (string, error) {
	var b bytes.Buffer
	if err := xml.EscapeText(&b, []byte(raw)); err != nil {
		return "", err
	}
	return b.String(), nil
}

func buildScheduledTaskXML(userSID, exePath, workDir string) (string, error) {
	sid := strings.TrimSpace(userSID)
	exe := strings.TrimSpace(exePath)
	wd := strings.TrimSpace(workDir)
	if sid == "" {
		return "", errors.New("empty user SID for scheduled task")
	}
	if exe == "" {
		return "", errors.New("empty executable path for scheduled task")
	}
	if wd == "" {
		wd = filepath.Dir(exe)
	}

	escSID, err := xmlEscapeString(sid)
	if err != nil {
		return "", err
	}
	escExe, err := xmlEscapeString(exe)
	if err != nil {
		return "", err
	}
	escWD, err := xmlEscapeString(wd)
	if err != nil {
		return "", err
	}

	return fmt.Sprintf(`<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>%s</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>%s</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>%s</Command>
      <WorkingDirectory>%s</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
`, escSID, escSID, escExe, escWD), nil
}

func currentUserSID() (string, error) {
	tu, err := windows.GetCurrentProcessToken().GetTokenUser()
	if err != nil {
		return "", err
	}
	return tu.User.Sid.String(), nil
}

func encodeUTF16LE(s string) []byte {
	runes := utf16.Encode([]rune(s))
	buf := make([]byte, len(runes)*2)
	for i, r := range runes {
		binary.LittleEndian.PutUint16(buf[i*2:], r)
	}
	return buf
}

func encodeUTF16LEWithBOM(s string) []byte {
	payload := encodeUTF16LE(s)
	buf := make([]byte, 2+len(payload))
	buf[0] = 0xFF
	buf[1] = 0xFE
	copy(buf[2:], payload)
	return buf
}

func decodeSchtasksOutput(raw []byte) string {
	if len(raw) >= 2 && raw[0] == 0xFF && raw[1] == 0xFE {
		data := raw[2:]
		n := len(data) / 2
		u16 := make([]uint16, n)
		for i := 0; i < n; i++ {
			u16[i] = binary.LittleEndian.Uint16(data[i*2:])
		}
		return string(utf16.Decode(u16))
	}
	return string(raw)
}

func runSchtasks(args ...string) ([]byte, error) {
	cmd := exec.Command("schtasks.exe", args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	return cmd.CombinedOutput()
}

func deleteScheduledTaskBestEffort() {
	_, _ = runSchtasks("/Delete", "/TN", config.ScheduledTaskPath, "/F")
}

// RunScheduledTask déclenche l'exécution immédiate de la tâche planifiée système.
func RunScheduledTask() bool {
	_, err := runSchtasks("/Run", "/TN", config.ScheduledTaskPath)
	return err == nil
}

// SetAutoStart active ou désactive le lancement automatique à l'ouverture de session Windows.
func SetAutoStart(enabled bool) error {
	if config.ActiveInstallScope() == config.InstallScopeSystem {
		deleteRunValueIgnoreMissing(registry.LOCAL_MACHINE)
		if !enabled {
			if _, err := runSchtasks("/Query", "/TN", config.ScheduledTaskPath); err != nil {
				return nil
			}
			if out, err := runSchtasks("/Delete", "/TN", config.ScheduledTaskPath, "/F"); err != nil {
				return fmt.Errorf("failed to delete scheduled task: %w (%s)", err, strings.TrimSpace(string(out)))
			}
			return nil
		}

		sid, err := currentUserSID()
		if err != nil {
			return fmt.Errorf("failed to resolve current user SID: %w", err)
		}
		xmlData, err := buildScheduledTaskXML(sid, config.InstalledExePathForScope(config.InstallScopeSystem), config.SystemInstallDir())
		if err != nil {
			return err
		}
		tmpFile, err := os.CreateTemp("", "echo-task-*.xml")
		if err != nil {
			return err
		}
		tmpPath := tmpFile.Name()
		defer func() { _ = os.Remove(tmpPath) }()
		if _, err := tmpFile.Write(encodeUTF16LEWithBOM(xmlData)); err != nil {
			_ = tmpFile.Close()
			return err
		}
		if err := tmpFile.Close(); err != nil {
			return err
		}
		if out, err := runSchtasks("/Create", "/TN", config.ScheduledTaskPath, "/XML", tmpPath, "/F"); err != nil {
			return fmt.Errorf("failed to create scheduled task: %w (%s)", err, strings.TrimSpace(string(out)))
		}
		return nil
	}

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

// IsAutoStartEnabled indique si le démarrage automatique est actif pour le scope courant.
func IsAutoStartEnabled() bool {
	if config.ActiveInstallScope() == config.InstallScopeSystem {
		out, err := runSchtasks("/Query", "/TN", config.ScheduledTaskPath, "/XML")
		if err != nil {
			return false
		}
		return !strings.Contains(strings.ToLower(decodeSchtasksOutput(out)), "<enabled>false</enabled>")
	}

	k, err := registry.OpenKey(registry.CURRENT_USER, regRunPath, registry.QUERY_VALUE)
	if err != nil {
		return false
	}
	defer k.Close()
	val, _, err := k.GetStringValue(regRunValueName)
	return err == nil && strings.TrimSpace(val) != ""
}

func deleteEmptyTaskFolderBestEffort() {
	folderName := strings.TrimPrefix(config.ScheduledTaskFolder, `\`)
	psCmd := fmt.Sprintf(
		"try { $svc = New-Object -ComObject Schedule.Service; $svc.Connect(); "+
			"$root = $svc.GetFolder('\\'); $f = $root.GetFolder('%s'); "+
			"if ($f.GetTasks(1).Count -eq 0 -and $f.GetFolders(0).Count -eq 0) { $root.DeleteFolder('%s', 0) } } catch {}",
		strings.ReplaceAll(folderName, "'", "''"),
		strings.ReplaceAll(folderName, "'", "''"),
	)
	cmd := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", psCmd)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	_ = cmd.Run()
}

func resolveUninstallScope() string {
	scope := config.ActiveInstallScope()
	if scope == config.InstallScopeUser && DetectInstalledScope() == config.InstallScopeSystem {
		return config.InstallScopeSystem
	}
	return scope
}

func buildDeferredCleanupPS(dirs []string) string {
	seen := make(map[string]struct{}, len(dirs))
	var quoted []string
	for _, d := range dirs {
		clean := filepath.Clean(strings.TrimSpace(d))
		if clean == "" || clean == "." {
			continue
		}
		key := strings.ToLower(clean)
		if _, exists := seen[key]; exists {
			continue
		}
		seen[key] = struct{}{}
		quoted = append(quoted, "'"+strings.ReplaceAll(clean, "'", "''")+"'")
	}
	if len(quoted) == 0 {
		return ""
	}
	return fmt.Sprintf(`$dirs = @(%s)
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Milliseconds 300
    $remaining = $false
    foreach ($d in $dirs) {
        if (Test-Path -LiteralPath $d) {
            Remove-Item -LiteralPath $d -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $d) {
            $remaining = $true
        } else {
            $p = Split-Path -Parent $d
            if ($p -and (Test-Path -LiteralPath $p) -and (@(Get-ChildItem -LiteralPath $p -Force -ErrorAction SilentlyContinue).Count -eq 0)) {
                Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
            }
        }
    }
    if (-not $remaining) { break }
}`, strings.Join(quoted, ", "))
}

func uninstallCore(scope string, stopOthers bool) error {
	if stopOthers {
		KillPreviousInstances()
	}

	hasSystemTask := scope == config.InstallScopeSystem
	if !hasSystemTask {
		_, err := runSchtasks("/Query", "/TN", config.ScheduledTaskPath)
		hasSystemTask = err == nil
	}
	if hasSystemTask {
		deleteScheduledTaskBestEffort()
		deleteEmptyTaskFolderBestEffort()
	}
	deleteRunValueIgnoreMissing(registry.CURRENT_USER)
	deleteRunValueIgnoreMissing(registry.LOCAL_MACHINE)
	deleteProtocolAndUninstallKeys(registry.CURRENT_USER)
	deleteProtocolAndUninstallKeys(registry.LOCAL_MACHINE)

	for _, sc := range []string{config.InstallScopeUser, config.InstallScopeSystem} {
		if lnk := startMenuShortcutPathForScope(sc); lnk != "" {
			_ = os.Remove(lnk)
		}
	}

	dataDir := config.DataDir()
	installDir := config.InstallDirForScope(scope)

	_ = os.Remove(config.CredentialsPath())
	_ = os.Remove(config.IPCFilePath())
	_ = os.Remove(config.SettingsFilePath())
	for _, dir := range []string{dataDir, installDir} {
		_ = os.Remove(filepath.Join(dir, config.FFmpegExeName))
		_ = os.Remove(filepath.Join(dir, config.FFmpegSHA256Name))
	}

	psScript := buildDeferredCleanupPS([]string{dataDir, installDir})
	if psScript == "" {
		return nil
	}
	encoded := base64.StdEncoding.EncodeToString(encodeUTF16LE(psScript))
	cmd := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", encoded)
	cmd.Dir = os.TempDir()
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: windows.CREATE_NO_WINDOW}
	return cmd.Start()
}

func relaunchUninstallIfNeeded(scope string) (relaunching bool, err error) {
	if scope != config.InstallScopeSystem || IsElevated() {
		return false, nil
	}
	cancelled, err := RelaunchElevated([]string{"--uninstall", "--scope=system"})
	if err != nil {
		return false, err
	}
	if cancelled {
		return false, errors.New("administrator approval is required to uninstall system installation")
	}
	return true, nil
}

// UninstallSelf arrête l'instance active, purge les clés registre/fichiers et planifie la suppression des dossiers.
func UninstallSelf() error {
	scope := resolveUninstallScope()
	if relaunching, err := relaunchUninstallIfNeeded(scope); err != nil {
		return err
	} else if relaunching {
		return nil
	}
	return uninstallCore(scope, true)
}

// UninstallFromRunningInstance purge les clés registre/fichiers et planifie la suppression des dossiers depuis l'instance active.
func UninstallFromRunningInstance() error {
	scope := resolveUninstallScope()
	if relaunching, err := relaunchUninstallIfNeeded(scope); err != nil {
		return err
	} else if relaunching {
		return nil
	}
	return uninstallCore(scope, false)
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
		root := registryRootForScope(config.ActiveInstallScope())
		if k, err := registry.OpenKey(root, regUninstallPath, registry.SET_VALUE); err == nil {
			_ = k.SetStringValue("DisplayVersion", ver)
			_ = k.Close()
		}
	}

	if err := exec.Command(installedExe).Start(); err != nil {
		return fmt.Errorf("failed to start updated agent: %w", err)
	}
	return nil
}
