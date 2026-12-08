// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package installer

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"echo-desktop-agent/internal/config"
)

const maxUpdateDownloadBytes int64 = 128 * 1024 * 1024

func parseVersionParts(v string) ([]int, bool) {
	s := strings.TrimSpace(v)
	if len(s) > 0 && (s[0] == 'v' || s[0] == 'V') {
		s = strings.TrimSpace(s[1:])
	}
	if s == "" {
		return nil, false
	}
	rawParts := strings.Split(s, ".")
	parts := make([]int, 0, len(rawParts))
	for _, seg := range rawParts {
		if seg == "" {
			return nil, false
		}
		for i := 0; i < len(seg); i++ {
			if seg[i] < '0' || seg[i] > '9' {
				return nil, false
			}
		}
		n, err := strconv.Atoi(seg)
		if err != nil || n < 0 {
			return nil, false
		}
		parts = append(parts, n)
	}
	return parts, true
}

// CompareVersions compare deux chaînes de version numériques (A.B.C / A.B.C.D) en retournant -1, 0 ou 1.
func CompareVersions(a, b string) int {
	pa, _ := parseVersionParts(a)
	pb, _ := parseVersionParts(b)
	maxLen := len(pa)
	if len(pb) > maxLen {
		maxLen = len(pb)
	}
	for i := 0; i < maxLen; i++ {
		var va, vb int
		if i < len(pa) {
			va = pa[i]
		}
		if i < len(pb) {
			vb = pb[i]
		}
		if va < vb {
			return -1
		}
		if va > vb {
			return 1
		}
	}
	return 0
}

// IsUpdateAvailable indique si latestVersion est une version numérique strictement supérieure à currentVersion.
func IsUpdateAvailable(currentVersion, latestVersion string) bool {
	parts, ok := parseVersionParts(latestVersion)
	if !ok || len(parts) == 0 {
		return false
	}
	return CompareVersions(currentVersion, latestVersion) < 0
}

// BuildAgentDownloadURL dérive l'URL HTTPS/HTTP de téléchargement depuis l'URL WebSocket de l'agent.
func BuildAgentDownloadURL(wsURL string) (string, error) {
	trimmed := strings.TrimSpace(wsURL)
	if trimmed == "" {
		return "", errors.New("websocket URL is empty")
	}
	u, err := url.Parse(trimmed)
	if err != nil {
		return "", fmt.Errorf("invalid websocket URL: %w", err)
	}
	switch strings.ToLower(u.Scheme) {
	case "wss":
		u.Scheme = "https"
	case "ws":
		u.Scheme = "http"
	case "https", "http":
	default:
		return "", fmt.Errorf("unsupported URL scheme: %s", u.Scheme)
	}
	if strings.TrimSpace(u.Host) == "" {
		return "", errors.New("websocket URL host is missing")
	}

	cleanPath := strings.TrimRight(u.Path, "/")
	switch {
	case strings.HasSuffix(cleanPath, "/agent/connect"):
		u.Path = strings.TrimSuffix(cleanPath, "/agent/connect") + "/agent/download"
	case cleanPath == "":
		u.Path = "/echo/v1/desktop/agent/download"
	case strings.HasSuffix(cleanPath, "/agent/download"):
		u.Path = cleanPath
	default:
		u.Path = cleanPath + "/agent/download"
	}
	u.RawQuery = ""
	u.Fragment = ""
	return u.String(), nil
}

func isValidSHA256Hex(s string) bool {
	if len(s) != 64 {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		isDigit := c >= '0' && c <= '9'
		isHexLower := c >= 'a' && c <= 'f'
		if !isDigit && !isHexLower {
			return false
		}
	}
	return true
}

// DownloadAndVerifyUpdate télécharge le binaire de mise à jour et vérifie son empreinte SHA-256.
func DownloadAndVerifyUpdate(ctx context.Context, downloadURL, token, expectedSHA256, destPath string) (string, error) {
	if strings.TrimSpace(downloadURL) == "" {
		return "", errors.New("download URL is empty")
	}
	if strings.TrimSpace(destPath) == "" {
		return "", errors.New("destination path is empty")
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, downloadURL, nil)
	if err != nil {
		return "", fmt.Errorf("failed to create download request: %w", err)
	}
	if tok := strings.TrimSpace(token); tok != "" {
		req.Header.Set("Authorization", "Bearer "+tok)
	}
	req.Header.Set("User-Agent", "EchoDesktopAgent/"+config.AgentVersion)

	client := &http.Client{Timeout: 120 * time.Second}
	resp, err := client.Do(req)
	if err != nil {
		return "", fmt.Errorf("failed to download update: %w", err)
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("update download failed with HTTP status %d", resp.StatusCode)
	}

	if err := os.MkdirAll(filepath.Dir(destPath), 0o755); err != nil {
		return "", fmt.Errorf("failed to prepare destination directory: %w", err)
	}

	out, err := os.OpenFile(destPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o755)
	if err != nil {
		return "", fmt.Errorf("failed to create update file: %w", err)
	}

	hasher := sha256.New()
	written, copyErr := io.Copy(io.MultiWriter(out, hasher), io.LimitReader(resp.Body, maxUpdateDownloadBytes+1))
	closeErr := out.Close()
	if copyErr != nil {
		_ = os.Remove(destPath)
		return "", fmt.Errorf("failed to write update file: %w", copyErr)
	}
	if closeErr != nil {
		_ = os.Remove(destPath)
		return "", fmt.Errorf("failed to close update file: %w", closeErr)
	}
	if written > maxUpdateDownloadBytes {
		_ = os.Remove(destPath)
		return "", errors.New("downloaded update exceeds maximum size limit (128 MiB)")
	}
	if written == 0 {
		_ = os.Remove(destPath)
		return "", errors.New("downloaded update file is empty")
	}

	actualSHA := hex.EncodeToString(hasher.Sum(nil))
	wantSHA := strings.ToLower(strings.TrimSpace(expectedSHA256))
	if wantSHA == "" {
		wantSHA = strings.ToLower(strings.TrimSpace(resp.Header.Get("X-Checksum-SHA256")))
	}
	if !isValidSHA256Hex(wantSHA) {
		_ = os.Remove(destPath)
		return "", errors.New("missing or invalid SHA-256 checksum for update")
	}
	if actualSHA != wantSHA {
		_ = os.Remove(destPath)
		return "", fmt.Errorf("update SHA-256 mismatch: expected %s, got %s", wantSHA, actualSHA)
	}
	return actualSHA, nil
}
