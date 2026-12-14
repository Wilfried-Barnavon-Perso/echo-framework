// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package credentials

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"echo-desktop-agent/internal/config"
)

const exchangeTimeout = 15 * time.Second

// StoredCredentials contient les secrets persistés localement via DPAPI.
type StoredCredentials struct {
	Version     int    `json:"version"`
	WSURL       string `json:"ws_url"`
	ExchangeURL string `json:"exchange_url"`
	DeviceID    string `json:"device_id"`
	DeviceName  string `json:"device_name"`
	Token       string `json:"token"`
}

// PairingPayload représente la charge utile issue d'un fichier echo-pairing.json ou d'une URI echo-desktop://.
type PairingPayload struct {
	Version     int    `json:"version"`
	WSURL       string `json:"ws_url"`
	ExchangeURL string `json:"exchange_url"`
	PairingCode string `json:"pairing_code"`
	Code        string `json:"code,omitempty"`
	DeviceID    string `json:"device_id"`
	DeviceName  string `json:"device_name"`
	ExpiresAt   int64  `json:"expires_at"`
}

func (p *PairingPayload) normalize() {
	p.WSURL = strings.TrimSpace(p.WSURL)
	p.ExchangeURL = strings.TrimSpace(p.ExchangeURL)
	p.PairingCode = strings.TrimSpace(p.PairingCode)
	p.Code = strings.TrimSpace(p.Code)
	if p.PairingCode == "" && p.Code != "" {
		p.PairingCode = p.Code
	}
	p.DeviceID = strings.TrimSpace(p.DeviceID)
	p.DeviceName = strings.TrimSpace(p.DeviceName)
	if p.Version == 0 {
		p.Version = 1
	}
}

func validateHTTPURL(raw string) error {
	u, err := url.Parse(raw)
	if err != nil {
		return err
	}
	scheme := strings.ToLower(u.Scheme)
	if (scheme != "http" && scheme != "https") || u.Host == "" {
		return errors.New("invalid HTTP/HTTPS URL")
	}
	return nil
}

func validatePairingPayload(p *PairingPayload) error {
	p.normalize()
	if err := validateHTTPURL(p.ExchangeURL); err != nil {
		return fmt.Errorf("invalid exchange_url: %w", err)
	}
	if !strings.HasPrefix(p.PairingCode, "ecp_v1.") {
		return errors.New("invalid pairing_code (ecp_v1. prefix required)")
	}
	return nil
}

// ParsePairURI analyse une URI echo-desktop://pair?exchange_url=...&code=...
func ParsePairURI(raw string) (PairingPayload, error) {
	trimmed := strings.TrimSpace(raw)
	u, err := url.Parse(trimmed)
	if err != nil {
		return PairingPayload{}, fmt.Errorf("invalid pairing URI: %w", err)
	}
	if !strings.EqualFold(u.Scheme, config.PairURIScheme) {
		return PairingPayload{}, fmt.Errorf("invalid URI scheme: %s", u.Scheme)
	}
	host := strings.ToLower(strings.Trim(u.Host, "/"))
	path := strings.ToLower(strings.Trim(u.Path, "/"))
	if host != "pair" && !(host == "" && path == "pair") {
		return PairingPayload{}, fmt.Errorf("unknown URI action: host=%q path=%q", u.Host, u.Path)
	}

	q := u.Query()
	code := q.Get("code")
	if code == "" {
		code = q.Get("pairing_code")
	}
	payload := PairingPayload{
		Version:     1,
		WSURL:       q.Get("ws_url"),
		ExchangeURL: q.Get("exchange_url"),
		PairingCode: code,
		DeviceID:    q.Get("device_id"),
		DeviceName:  q.Get("device_name"),
	}
	if err := validatePairingPayload(&payload); err != nil {
		return PairingPayload{}, err
	}
	return payload, nil
}

// LoadPairingFile charge et valide un fichier JSON echo-pairing.json.
func LoadPairingFile(path string) (PairingPayload, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return PairingPayload{}, err
	}
	var payload PairingPayload
	if err := json.Unmarshal(data, &payload); err != nil {
		return PairingPayload{}, fmt.Errorf("invalid echo-pairing.json: %w", err)
	}
	if err := validatePairingPayload(&payload); err != nil {
		return PairingPayload{}, err
	}
	return payload, nil
}

// FindNearbyPairingFile recherche echo-pairing.json près de l'exécutable ou dans le dossier courant/installé.
func FindNearbyPairingFile(exePath string) string {
	var dirs []string
	seen := make(map[string]bool)
	addDir := func(d string) {
		d = strings.TrimSpace(d)
		if d == "" {
			return
		}
		clean := filepath.Clean(d)
		key := strings.ToLower(clean)
		if !seen[key] {
			seen[key] = true
			dirs = append(dirs, clean)
		}
	}

	if selfExe, err := os.Executable(); err == nil && selfExe != "" {
		addDir(filepath.Dir(selfExe))
	}
	if exePath != "" {
		addDir(filepath.Dir(exePath))
	}
	if cwd, err := os.Getwd(); err == nil && cwd != "" {
		addDir(cwd)
	}
	addDir(config.InstallDir())
	addDir(config.DataDir())

	for _, dir := range dirs {
		cand := filepath.Join(dir, config.PairingFileName)
		if st, err := os.Stat(cand); err == nil && !st.IsDir() {
			return cand
		}
	}
	return ""
}

func deriveWSURLFromExchange(exchangeURL string) string {
	u, err := url.Parse(exchangeURL)
	if err != nil || u.Host == "" {
		return ""
	}
	wsScheme := "ws"
	if strings.EqualFold(u.Scheme, "https") {
		wsScheme = "wss"
	}
	return wsScheme + "://" + u.Host + "/echo/v1/desktop/agent/connect"
}

// ExchangePairingCode échange un code jetable ecp_v1 contre un jeton persistant ecd_v1.
func ExchangePairingCode(ctx context.Context, payload PairingPayload, osInfo string) (StoredCredentials, error) {
	if err := validatePairingPayload(&payload); err != nil {
		return StoredCredentials{}, err
	}

	reqBody, err := json.Marshal(struct {
		PairingCode string `json:"pairing_code"`
		OSInfo      string `json:"os_info"`
	}{
		PairingCode: payload.PairingCode,
		OSInfo:      strings.TrimSpace(osInfo),
	})
	if err != nil {
		return StoredCredentials{}, err
	}

	reqCtx, cancel := context.WithTimeout(ctx, exchangeTimeout)
	defer cancel()

	req, err := http.NewRequestWithContext(reqCtx, http.MethodPost, payload.ExchangeURL, bytes.NewReader(reqBody))
	if err != nil {
		return StoredCredentials{}, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", "EchoDesktopAgent/"+config.AgentVersion)

	client := &http.Client{Timeout: exchangeTimeout}
	resp, err := client.Do(req)
	if err != nil {
		return StoredCredentials{}, fmt.Errorf("failed to connect to ECHO server: %w", err)
	}
	defer resp.Body.Close()

	bodyBytes, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return StoredCredentials{}, fmt.Errorf("failed to read HTTP %d response: %w", resp.StatusCode, err)
	}

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		var errPayload struct {
			Detail string `json:"detail"`
		}
		_ = json.Unmarshal(bodyBytes, &errPayload)
		detail := strings.TrimSpace(errPayload.Detail)
		if detail == "" {
			detail = strings.TrimSpace(string(bodyBytes))
		}
		return StoredCredentials{}, fmt.Errorf("pairing failed (HTTP %d): %s", resp.StatusCode, detail)
	}

	var okPayload struct {
		DeviceID   string `json:"device_id"`
		Name       string `json:"name"`
		DeviceName string `json:"device_name"`
		Token      string `json:"token"`
		WSURL      string `json:"ws_url"`
	}
	if err := json.Unmarshal(bodyBytes, &okPayload); err != nil {
		return StoredCredentials{}, fmt.Errorf("invalid exchange response: %w", err)
	}
	if strings.TrimSpace(okPayload.DeviceID) == "" || !strings.HasPrefix(strings.TrimSpace(okPayload.Token), "ecd_v1.") {
		return StoredCredentials{}, errors.New("missing token or device_id in server response")
	}

	wsURL := strings.TrimSpace(okPayload.WSURL)
	if wsURL == "" {
		wsURL = payload.WSURL
	}
	if wsURL == "" {
		wsURL = deriveWSURLFromExchange(payload.ExchangeURL)
	}
	if wsURL == "" {
		return StoredCredentials{}, errors.New("missing ws_url after exchange")
	}

	devName := strings.TrimSpace(okPayload.Name)
	if devName == "" {
		devName = strings.TrimSpace(okPayload.DeviceName)
	}
	if devName == "" {
		devName = payload.DeviceName
	}

	return StoredCredentials{
		Version:     1,
		WSURL:       wsURL,
		ExchangeURL: payload.ExchangeURL,
		DeviceID:    strings.TrimSpace(okPayload.DeviceID),
		DeviceName:  devName,
		Token:       strings.TrimSpace(okPayload.Token),
	}, nil
}

// SaveCredentials sérialise, chiffre via DPAPI et écrit atomiquement le fichier de credentials.
func SaveCredentials(path string, creds StoredCredentials) error {
	if creds.Version == 0 {
		creds.Version = 1
	}
	plain, err := json.Marshal(creds)
	if err != nil {
		return err
	}
	cipherBytes, err := Protect(plain)
	if err != nil {
		return err
	}
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	tmpPath := fmt.Sprintf("%s.tmp.%d", path, os.Getpid())
	if err := os.WriteFile(tmpPath, cipherBytes, 0o600); err != nil {
		return err
	}
	if err := os.Rename(tmpPath, path); err != nil {
		_ = os.Remove(tmpPath)
		return err
	}
	return nil
}

// LoadCredentials lit et déchiffre les credentials DPAPI depuis le disque.
func LoadCredentials(path string) (StoredCredentials, error) {
	cipherBytes, err := os.ReadFile(path)
	if err != nil {
		return StoredCredentials{}, err
	}
	plain, err := Unprotect(cipherBytes)
	if err != nil {
		return StoredCredentials{}, err
	}
	var creds StoredCredentials
	if err := json.Unmarshal(plain, &creds); err != nil {
		return StoredCredentials{}, err
	}
	if strings.TrimSpace(creds.Token) == "" || strings.TrimSpace(creds.WSURL) == "" {
		return StoredCredentials{}, errors.New("incomplete credentials")
	}
	return creds, nil
}

// ClearCredentials supprime le fichier de credentials s'il existe.
func ClearCredentials(path string) error {
	err := os.Remove(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return err
}
