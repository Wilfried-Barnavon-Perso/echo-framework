// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package installer

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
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

// AgentSettings stocke les préférences locales persistantes de l'agent (%LOCALAPPDATA%\ECHO\DesktopAgent\settings.json).
type AgentSettings struct {
	AutoUpdate                  bool   `json:"auto_update"`
	LastAutoUpdateSHA256        string `json:"last_auto_update_sha256,omitempty"`
	PendingUpdatedNoticeVersion string `json:"pending_updated_notice_version,omitempty"`
}

type rawAgentSettings struct {
	AutoUpdate                  *bool  `json:"auto_update"`
	LastAutoUpdateSHA256        string `json:"last_auto_update_sha256,omitempty"`
	PendingUpdatedNoticeVersion string `json:"pending_updated_notice_version,omitempty"`
}

var settingsMu sync.Mutex

// DefaultSettings retourne les préférences par défaut de l'agent (mise à jour automatique activée).
func DefaultSettings() AgentSettings {
	return AgentSettings{AutoUpdate: true}
}

// LoadSettingsFrom lit les préférences depuis path, avec repli sur DefaultSettings() si absent ou invalide.
func LoadSettingsFrom(path string) AgentSettings {
	def := DefaultSettings()
	if strings.TrimSpace(path) == "" {
		return def
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return def
	}
	var raw rawAgentSettings
	if err := json.Unmarshal(data, &raw); err != nil {
		return def
	}
	out := def
	if raw.AutoUpdate != nil {
		out.AutoUpdate = *raw.AutoUpdate
	}
	out.LastAutoUpdateSHA256 = strings.ToLower(strings.TrimSpace(raw.LastAutoUpdateSHA256))
	out.PendingUpdatedNoticeVersion = strings.TrimSpace(raw.PendingUpdatedNoticeVersion)
	return out
}

// SaveSettingsTo écrit atomiquement les préférences locales dans path.
func SaveSettingsTo(path string, s AgentSettings) error {
	if strings.TrimSpace(path) == "" {
		return errors.New("settings file path is empty")
	}
	s.LastAutoUpdateSHA256 = strings.ToLower(strings.TrimSpace(s.LastAutoUpdateSHA256))
	s.PendingUpdatedNoticeVersion = strings.TrimSpace(s.PendingUpdatedNoticeVersion)

	payload, err := json.MarshalIndent(s, "", "  ")
	if err != nil {
		return fmt.Errorf("failed to serialize settings: %w", err)
	}
	payload = append(payload, '\n')

	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("failed to create settings directory: %w", err)
	}
	tmpFile, err := os.CreateTemp(dir, "settings.json.tmp.*")
	if err != nil {
		return fmt.Errorf("failed to create temporary settings file: %w", err)
	}
	tmpPath := tmpFile.Name()
	if _, err := tmpFile.Write(payload); err != nil {
		_ = tmpFile.Close()
		_ = os.Remove(tmpPath)
		return fmt.Errorf("failed to write temporary settings file: %w", err)
	}
	if err := tmpFile.Sync(); err != nil {
		_ = tmpFile.Close()
		_ = os.Remove(tmpPath)
		return fmt.Errorf("failed to sync temporary settings file: %w", err)
	}
	if err := tmpFile.Close(); err != nil {
		_ = os.Remove(tmpPath)
		return fmt.Errorf("failed to close temporary settings file: %w", err)
	}
	if err := os.Rename(tmpPath, path); err != nil {
		_ = os.Remove(tmpPath)
		return fmt.Errorf("failed to activate settings file: %w", err)
	}
	return nil
}

// LoadSettings charge les préférences depuis l'emplacement standard de l'agent.
func LoadSettings() AgentSettings {
	settingsMu.Lock()
	defer settingsMu.Unlock()
	return LoadSettingsFrom(config.SettingsFilePath())
}

// IsAutoUpdateEnabled indique si la mise à jour automatique est activée (true par défaut).
func IsAutoUpdateEnabled() bool {
	return LoadSettings().AutoUpdate
}

// SetAutoUpdateEnabled modifie et persiste l'option de mise à jour automatique.
func SetAutoUpdateEnabled(enabled bool) error {
	settingsMu.Lock()
	defer settingsMu.Unlock()
	path := config.SettingsFilePath()
	cur := LoadSettingsFrom(path)
	cur.AutoUpdate = enabled
	return SaveSettingsTo(path, cur)
}

// ShouldSkipAutoUpdate retourne true si targetSHA256 a déjà été appliqué automatiquement (garde anti-boucle).
func ShouldSkipAutoUpdate(s AgentSettings, targetSHA256 string) bool {
	want := strings.ToLower(strings.TrimSpace(targetSHA256))
	last := strings.ToLower(strings.TrimSpace(s.LastAutoUpdateSHA256))
	return want != "" && last != "" && want == last
}

// RecordAutoUpdateAppliedTo persiste le hash appliqué automatiquement et arme la notification post-redémarrage dans path.
func RecordAutoUpdateAppliedTo(path, appliedSHA256, targetVersion string) error {
	cur := LoadSettingsFrom(path)
	cur.LastAutoUpdateSHA256 = strings.ToLower(strings.TrimSpace(appliedSHA256))
	cur.PendingUpdatedNoticeVersion = strings.TrimSpace(targetVersion)
	return SaveSettingsTo(path, cur)
}

// RecordAutoUpdateApplied persiste le marqueur anti-boucle et la bulle post-redémarrage dans settings.json.
func RecordAutoUpdateApplied(appliedSHA256, targetVersion string) error {
	settingsMu.Lock()
	defer settingsMu.Unlock()
	return RecordAutoUpdateAppliedTo(config.SettingsFilePath(), appliedSHA256, targetVersion)
}

// RollbackAutoUpdateAppliedTo restaure le marqueur précédent dans path si ApplySelfUpdate échoue.
func RollbackAutoUpdateAppliedTo(path, previousSHA256 string) error {
	cur := LoadSettingsFrom(path)
	cur.LastAutoUpdateSHA256 = strings.ToLower(strings.TrimSpace(previousSHA256))
	cur.PendingUpdatedNoticeVersion = ""
	return SaveSettingsTo(path, cur)
}

// RollbackAutoUpdateApplied restaure l'état précédent dans settings.json en cas d'échec de ApplySelfUpdate.
func RollbackAutoUpdateApplied(previousSHA256 string) error {
	settingsMu.Lock()
	defer settingsMu.Unlock()
	return RollbackAutoUpdateAppliedTo(config.SettingsFilePath(), previousSHA256)
}

// ConsumePendingUpdateNoticeFrom consomme une seule fois la notification post-redémarrage si elle correspond à currentVersion.
func ConsumePendingUpdateNoticeFrom(path, currentVersion string) string {
	cur := LoadSettingsFrom(path)
	pending := strings.TrimSpace(cur.PendingUpdatedNoticeVersion)
	if pending == "" {
		return ""
	}
	cur.PendingUpdatedNoticeVersion = ""
	_ = SaveSettingsTo(path, cur)
	if CompareVersions(pending, currentVersion) == 0 {
		return strings.TrimSpace(currentVersion)
	}
	return ""
}

// ConsumePendingUpdateNotice consomme la notification post-mise à jour automatique dans settings.json.
func ConsumePendingUpdateNotice(currentVersion string) string {
	settingsMu.Lock()
	defer settingsMu.Unlock()
	return ConsumePendingUpdateNoticeFrom(config.SettingsFilePath(), currentVersion)
}
