// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"echo-desktop-agent/internal/capture"
	"echo-desktop-agent/internal/config"
	"echo-desktop-agent/internal/credentials"
	"echo-desktop-agent/internal/installer"
	"echo-desktop-agent/internal/protocol"
	"echo-desktop-agent/internal/tray"
)

func exchangeAndSaveFromInput(ctx context.Context, raw string) (credentials.StoredCredentials, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return credentials.StoredCredentials{}, errors.New("empty pairing input")
	}

	var payload credentials.PairingPayload
	var err error
	if strings.HasPrefix(strings.ToLower(trimmed), config.PairURIScheme+"://") {
		payload, err = credentials.ParsePairURI(trimmed)
	} else if strings.Contains(trimmed, "|") {
		parts := strings.SplitN(trimmed, "|", 2)
		payload = credentials.PairingPayload{
			Version:     1,
			ExchangeURL: strings.TrimSpace(parts[0]),
			PairingCode: strings.TrimSpace(parts[1]),
		}
	} else {
		return credentials.StoredCredentials{}, errors.New("expected format: echo-desktop://pair?... or <exchange_url>|<ecp_v1...>")
	}
	if err != nil {
		return credentials.StoredCredentials{}, err
	}

	creds, err := credentials.ExchangePairingCode(ctx, payload, config.OSInfoString())
	if err != nil {
		return credentials.StoredCredentials{}, err
	}
	if err := credentials.SaveCredentials(config.CredentialsPath(), creds); err != nil {
		return credentials.StoredCredentials{}, err
	}
	return creds, nil
}

func consumeNearbyPairingIfNeeded(ctx context.Context, selfExe string) {
	pairingFile := credentials.FindNearbyPairingFile(selfExe)
	if pairingFile == "" {
		return
	}
	payload, err := credentials.LoadPairingFile(pairingFile)
	if err != nil {
		return
	}
	creds, err := credentials.ExchangePairingCode(ctx, payload, config.OSInfoString())
	if err != nil {
		return
	}
	if err := credentials.SaveCredentials(config.CredentialsPath(), creds); err == nil {
		_ = os.Remove(pairingFile)
	}
}

func main() {
	capture.InitDPIAwareness()
	installer.CleanupOldBinary()

	flagInstall := flag.Bool("install", false, "Install agent to %LOCALAPPDATA%\\ECHO\\DesktopAgent")
	flagUninstall := flag.Bool("uninstall", false, "Cleanly uninstall ECHO Desktop Agent")
	flagPair := flag.String("pair", "", "Pairing URI echo-desktop://pair?...")
	flagHeadless := flag.Bool("headless", false, "Run without System Tray icon")
	flagSilent := flag.Bool("silent", false, "Skip interactive confirmation dialog during installation")
	flagScope := flag.String("scope", "", "Installation scope: user or system")
	flagNoElevate := flag.Bool("no-elevate", false, "Skip automatic UAC elevation when launched from system install directory")
	flagVersion := flag.Bool("version", false, "Print version and exit")
	flag.Parse()

	if *flagScope != "" {
		normScope, ok := config.NormalizeInstallScope(*flagScope)
		if !ok {
			fmt.Fprintf(os.Stderr, "Invalid scope %q: must be 'user' or 'system'\n", *flagScope)
			os.Exit(2)
		}
		config.SetInstallScopeOverride(normScope)
	}

	if *flagVersion {
		fmt.Println(config.AgentVersion)
		return
	}

	if *flagUninstall {
		if *flagScope == "" {
			if detected := installer.DetectInstalledScope(); detected != "" {
				config.SetInstallScopeOverride(detected)
			}
		}
		if err := installer.UninstallSelf(); err != nil {
			fmt.Fprintf(os.Stderr, "Uninstall failed: %v\n", err)
			if !*flagHeadless {
				installer.ShowErrorDialog("ECHO Desktop Agent — Uninstall Error", err.Error())
			}
			os.Exit(1)
		}
		return
	}

	rootCtx, cancel := context.WithCancel(context.Background())
	defer cancel()

	selfExe, _ := os.Executable()

	// Auto-installation lorsqu'on exécute l'installeur hors du répertoire cible.
	if *flagInstall || (!installer.IsRunningFromInstallDir() && !*flagHeadless && *flagPair == "") {
		existingScope := installer.DetectInstalledScope()
		var targetScope string
		switch {
		case *flagScope != "":
			targetScope = config.ActiveInstallScope()
		case *flagInstall || *flagSilent:
			if existingScope != "" {
				targetScope = existingScope
			} else {
				targetScope = config.InstallScopeUser
			}
		default:
			proceed, chosen := installer.PromptInstallOptions(existingScope, config.AgentVersion)
			if !proceed {
				return
			}
			targetScope = chosen
		}

		config.SetInstallScopeOverride(targetScope)
		if targetScope == config.InstallScopeSystem && !installer.IsElevated() {
			cancelled, err := installer.RelaunchElevated([]string{"--install", "--scope=system", "--silent"})
			if cancelled {
				return
			}
			if err != nil {
				fmt.Fprintf(os.Stderr, "Elevation failed: %v\n", err)
				if !*flagHeadless {
					installer.ShowErrorDialog("ECHO Desktop Agent — Elevation Error", err.Error())
				}
				os.Exit(1)
			}
			return
		}

		installedExe, err := installer.InstallSelfForScope(targetScope, true)
		if err != nil {
			fmt.Fprintf(os.Stderr, "Installation failed: %v\n", err)
			if !*flagHeadless {
				installer.ShowErrorDialog("ECHO Desktop Agent — Installation Error", err.Error())
			}
			os.Exit(1)
		}
		if installedExe != "" {
			consumeNearbyPairingIfNeeded(rootCtx, selfExe)
			cmd := exec.Command(installedExe)
			cmd.Dir = filepath.Dir(installedExe)
			if err := cmd.Start(); err != nil {
				fmt.Fprintf(os.Stderr, "Failed to start installed agent: %v\n", err)
				if !*flagHeadless {
					installer.ShowErrorDialog("ECHO Desktop Agent — Launch Error", fmt.Sprintf("Installed to %s, but failed to start: %v", installedExe, err))
				}
				os.Exit(1)
			}
			return
		}
	}

	// Si l'agent système est lancé sans élévation, tenter la tâche planifiée puis l'élévation UAC.
	if installer.RunningInstallScope() == config.InstallScopeSystem && !installer.IsElevated() && !*flagHeadless && *flagPair == "" && !*flagNoElevate {
		if installer.RunScheduledTask() {
			return
		}
		if cancelled, err := installer.RelaunchElevated([]string{"--no-elevate"}); err == nil && !cancelled {
			return
		}
	}

	if *flagPair != "" {
		if installer.SendPairToRunningInstance(*flagPair) {
			return
		}
		if _, err := exchangeAndSaveFromInput(rootCtx, *flagPair); err != nil {
			fmt.Fprintf(os.Stderr, "Pairing failed: %v\n", err)
			os.Exit(1)
		}
	}

	installer.KillPreviousInstances()
	installer.CleanupOldBinary()

	// Si un echo-pairing.json subsiste à côté du binaire sans credentials encore valides, le consommer.
	if _, err := credentials.LoadCredentials(config.CredentialsPath()); err != nil {
		consumeNearbyPairingIfNeeded(rootCtx, selfExe)
	}

	creds, _ := credentials.LoadCredentials(config.CredentialsPath())
	client := protocol.NewClient(creds, config.CredentialsPath(), nil)

	_ = installer.StartIPCServer(
		rootCtx,
		func(uri string) {
			if newCreds, err := exchangeAndSaveFromInput(rootCtx, uri); err == nil {
				client.ReloadCredentials(newCreds)
			}
		},
		func() {
			cancel()
		},
	)

	go client.Run(rootCtx)

	if *flagHeadless {
		sigCh := make(chan os.Signal, 1)
		signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)
		select {
		case <-sigCh:
			cancel()
		case <-rootCtx.Done():
		}
		time.Sleep(150 * time.Millisecond)
		return
	}

	err := tray.Run(rootCtx, client, func(raw string) error {
		newCreds, err := exchangeAndSaveFromInput(rootCtx, raw)
		if err != nil {
			return err
		}
		client.ReloadCredentials(newCreds)
		return nil
	})
	cancel()
	if err != nil {
		fmt.Fprintf(os.Stderr, "Tray exited with error: %v\n", err)
		os.Exit(1)
	}
}
