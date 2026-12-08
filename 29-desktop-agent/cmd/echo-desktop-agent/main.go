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
		return credentials.StoredCredentials{}, errors.New("entrée d'appairage vide")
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
		return credentials.StoredCredentials{}, errors.New("format attendu : echo-desktop://pair?... ou <exchange_url>|<ecp_v1...>")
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

	flagInstall := flag.Bool("install", false, "Installer l'agent dans %LOCALAPPDATA%\\ECHO\\DesktopAgent")
	flagUninstall := flag.Bool("uninstall", false, "Désinstaller proprement ECHO Desktop Agent")
	flagPair := flag.String("pair", "", "URI d'appairage echo-desktop://pair?...")
	flagHeadless := flag.Bool("headless", false, "Exécuter sans icône System Tray")
	flagVersion := flag.Bool("version", false, "Afficher la version et quitter")
	flag.Parse()

	if *flagVersion {
		fmt.Println(config.AgentVersion)
		return
	}

	if *flagUninstall {
		if err := installer.UninstallSelf(); err != nil {
			fmt.Fprintf(os.Stderr, "Erreur désinstallation: %v\n", err)
			os.Exit(1)
		}
		return
	}

	rootCtx, cancel := context.WithCancel(context.Background())
	defer cancel()

	selfExe, _ := os.Executable()

	// Auto-installation lorsqu'on exécute l'installeur hors du répertoire cible.
	if *flagInstall || (!installer.IsRunningFromInstallDir() && !*flagHeadless && *flagPair == "") {
		installedExe, err := installer.InstallSelf(true)
		if err == nil && installedExe != "" {
			consumeNearbyPairingIfNeeded(rootCtx, selfExe)
			cmd := exec.Command(installedExe)
			if err := cmd.Start(); err == nil {
				return
			}
		}
	}

	if *flagPair != "" {
		if installer.SendPairToRunningInstance(*flagPair) {
			return
		}
		if _, err := exchangeAndSaveFromInput(rootCtx, *flagPair); err != nil {
			fmt.Fprintf(os.Stderr, "Erreur appairage: %v\n", err)
			os.Exit(1)
		}
	}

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
		fmt.Fprintf(os.Stderr, "Tray terminé en erreur: %v\n", err)
		os.Exit(1)
	}
}
