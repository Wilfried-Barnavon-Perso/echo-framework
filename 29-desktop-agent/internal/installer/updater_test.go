// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package installer

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"echo-desktop-agent/internal/config"
)

func TestCompareVersions(t *testing.T) {
	cases := []struct {
		a, b string
		want int
	}{
		{"6.41.2.1", "6.41.3", -1},
		{"v6.41.2.1", "6.41.2.1", 0},
		{"V6.42.0", "6.41.9.9", 1},
		{"6.41.2", "6.41.2.0", 0},
		{"6.41.2.1", "6.41.2", 1},
		{" 6.40.0.1 ", "6.41.0.0", -1},
	}
	for _, tc := range cases {
		if got := CompareVersions(tc.a, tc.b); got != tc.want {
			t.Errorf("CompareVersions(%q, %q) = %d, want %d", tc.a, tc.b, got, tc.want)
		}
	}
}

func TestIsUpdateAvailable(t *testing.T) {
	if IsUpdateAvailable("6.41.2.1", "") {
		t.Fatal("expected false for empty latestVersion")
	}
	if IsUpdateAvailable("6.41.2.1", "invalid-ver") {
		t.Fatal("expected false for non-numeric latestVersion")
	}
	if IsUpdateAvailable("6.41.2.1", "6.41.2.1") {
		t.Fatal("expected false for equal version")
	}
	if IsUpdateAvailable("6.41.2.1", "6.41.1.9") {
		t.Fatal("expected false for older version")
	}
	if !IsUpdateAvailable("6.41.2.1", "6.41.3") {
		t.Fatal("expected true for newer version 6.41.3")
	}
	if !IsUpdateAvailable("6.41.2.1", "v6.41.2.2") {
		t.Fatal("expected true for newer version v6.41.2.2")
	}
}

func TestBuildAgentDownloadURL(t *testing.T) {
	got, err := BuildAgentDownloadURL("wss://example.com/echo/v1/desktop/agent/connect?foo=1#bar")
	if err != nil {
		t.Fatalf("BuildAgentDownloadURL unexpected error: %v", err)
	}
	if got != "https://example.com/echo/v1/desktop/agent/download" {
		t.Fatalf("got %q, want https://example.com/echo/v1/desktop/agent/download", got)
	}

	gotRoot, err := BuildAgentDownloadURL("ws://127.0.0.1:8080")
	if err != nil {
		t.Fatalf("BuildAgentDownloadURL root unexpected error: %v", err)
	}
	if gotRoot != "http://127.0.0.1:8080/echo/v1/desktop/agent/download" {
		t.Fatalf("got %q, want http://127.0.0.1:8080/echo/v1/desktop/agent/download", gotRoot)
	}

	if _, err := BuildAgentDownloadURL(""); err == nil {
		t.Fatal("expected error for empty URL")
	}
	if _, err := BuildAgentDownloadURL("ftp://example.com/agent/connect"); err == nil {
		t.Fatal("expected error for invalid scheme")
	}
}

func TestDownloadAndVerifyUpdate(t *testing.T) {
	payload := []byte("MZ\x90\x00ECHO_DESKTOP_AGENT_TEST_BINARY_PAYLOAD")
	sum := sha256.Sum256(payload)
	validSHA := hex.EncodeToString(sum[:])

	t.Run("nominal_with_response_header", func(t *testing.T) {
		var gotAuth string
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			gotAuth = r.Header.Get("Authorization")
			w.Header().Set("X-Checksum-SHA256", strings.ToUpper(validSHA))
			_, _ = w.Write(payload)
		}))
		defer srv.Close()

		dest := filepath.Join(t.TempDir(), "agent.new.exe")
		gotSHA, err := DownloadAndVerifyUpdate(context.Background(), srv.URL, "ecd_v1.u1.d1.tok", "", dest)
		if err != nil {
			t.Fatalf("unexpected error: %v", err)
		}
		if gotAuth != "Bearer ecd_v1.u1.d1.tok" {
			t.Fatalf("unexpected Authorization header: %q", gotAuth)
		}
		if gotSHA != validSHA {
			t.Fatalf("got SHA %q, want %q", gotSHA, validSHA)
		}
		diskData, err := os.ReadFile(dest)
		if err != nil || string(diskData) != string(payload) {
			t.Fatalf("downloaded file mismatch (err=%v)", err)
		}
	})

	t.Run("sha256_mismatch_removes_dest", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			_, _ = w.Write(payload)
		}))
		defer srv.Close()

		dest := filepath.Join(t.TempDir(), "mismatch.exe")
		wrongSHA := strings.Repeat("0", 64)
		if _, err := DownloadAndVerifyUpdate(context.Background(), srv.URL, "tok", wrongSHA, dest); err == nil {
			t.Fatal("expected mismatch error")
		}
		if _, err := os.Stat(dest); !os.IsNotExist(err) {
			t.Fatal("expected corrupted file to be removed")
		}
	})

	t.Run("http_401", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.WriteHeader(http.StatusUnauthorized)
		}))
		defer srv.Close()

		dest := filepath.Join(t.TempDir(), "unauth.exe")
		if _, err := DownloadAndVerifyUpdate(context.Background(), srv.URL, "bad", validSHA, dest); err == nil {
			t.Fatal("expected HTTP 401 error")
		}
	})

	t.Run("missing_checksum", func(t *testing.T) {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			_, _ = w.Write(payload)
		}))
		defer srv.Close()

		dest := filepath.Join(t.TempDir(), "nosha.exe")
		if _, err := DownloadAndVerifyUpdate(context.Background(), srv.URL, "tok", "", dest); err == nil {
			t.Fatal("expected missing checksum error")
		}
		if _, err := os.Stat(dest); !os.IsNotExist(err) {
			t.Fatal("expected unverified file to be removed")
		}
	})
}

func TestAgentSettingsAndAutoUpdateGuards(t *testing.T) {
	t.Run("defaults_missing_empty_invalid", func(t *testing.T) {
		dir := t.TempDir()
		missing := LoadSettingsFrom(filepath.Join(dir, "nonexistent.json"))
		if !missing.AutoUpdate || missing.LastAutoUpdateSHA256 != "" || missing.PendingUpdatedNoticeVersion != "" {
			t.Fatalf("unexpected defaults for missing file: %+v", missing)
		}

		pureEmptyPath := filepath.Join(dir, "pure_empty.json")
		if err := os.WriteFile(pureEmptyPath, []byte(`{}`), 0o600); err != nil {
			t.Fatalf("write pure_empty.json: %v", err)
		}
		if pureEmpty := LoadSettingsFrom(pureEmptyPath); !pureEmpty.AutoUpdate {
			t.Fatal("expected AutoUpdate == true on literal {} JSON")
		}

		emptyObjPath := filepath.Join(dir, "empty_obj.json")
		if err := os.WriteFile(emptyObjPath, []byte(`{"last_auto_update_sha256":"  ABCDEF  "}`), 0o600); err != nil {
			t.Fatalf("write empty_obj.json: %v", err)
		}
		emptyObj := LoadSettingsFrom(emptyObjPath)
		if !emptyObj.AutoUpdate {
			t.Fatal("expected AutoUpdate == true when auto_update key is omitted")
		}
		if emptyObj.LastAutoUpdateSHA256 != "abcdef" {
			t.Fatalf("expected normalized sha256 'abcdef', got %q", emptyObj.LastAutoUpdateSHA256)
		}

		badJSONPath := filepath.Join(dir, "corrupt.json")
		if err := os.WriteFile(badJSONPath, []byte("{not valid json"), 0o600); err != nil {
			t.Fatalf("write corrupt.json: %v", err)
		}
		badJSON := LoadSettingsFrom(badJSONPath)
		if !badJSON.AutoUpdate {
			t.Fatal("expected AutoUpdate == true fallback on invalid JSON")
		}
	})

	t.Run("atomic_save_no_tmp_leftover", func(t *testing.T) {
		dir := t.TempDir()
		path := filepath.Join(dir, "settings.json")

		if err := SaveSettingsTo(path, AgentSettings{AutoUpdate: false}); err != nil {
			t.Fatalf("SaveSettingsTo(false): %v", err)
		}
		if got := LoadSettingsFrom(path); got.AutoUpdate {
			t.Fatal("expected AutoUpdate == false after first save")
		}

		if err := SaveSettingsTo(path, AgentSettings{AutoUpdate: true}); err != nil {
			t.Fatalf("SaveSettingsTo(true): %v", err)
		}
		if got := LoadSettingsFrom(path); !got.AutoUpdate {
			t.Fatal("expected AutoUpdate == true after second save")
		}

		tmpMatches, err := filepath.Glob(filepath.Join(dir, "*.tmp.*"))
		if err != nil {
			t.Fatalf("filepath.Glob: %v", err)
		}
		if len(tmpMatches) != 0 {
			t.Fatalf("unexpected leftover temp files: %v", tmpMatches)
		}
		entries, err := os.ReadDir(dir)
		if err != nil {
			t.Fatalf("os.ReadDir: %v", err)
		}
		if len(entries) != 1 || entries[0].Name() != "settings.json" {
			t.Fatalf("expected sole settings.json in dir, got %d entries", len(entries))
		}
	})

	t.Run("set_and_is_auto_update_enabled_env", func(t *testing.T) {
		t.Setenv("LOCALAPPDATA", t.TempDir())

		if !IsAutoUpdateEnabled() {
			t.Fatal("expected IsAutoUpdateEnabled() == true by default")
		}
		if err := SetAutoUpdateEnabled(false); err != nil {
			t.Fatalf("SetAutoUpdateEnabled(false): %v", err)
		}
		if IsAutoUpdateEnabled() {
			t.Fatal("expected IsAutoUpdateEnabled() == false")
		}
		if err := SetAutoUpdateEnabled(true); err != nil {
			t.Fatalf("SetAutoUpdateEnabled(true): %v", err)
		}
		if !IsAutoUpdateEnabled() {
			t.Fatal("expected IsAutoUpdateEnabled() == true")
		}
	})

	t.Run("should_skip_auto_update", func(t *testing.T) {
		shaA := "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
		shaB := "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210"

		if ShouldSkipAutoUpdate(AgentSettings{}, shaA) {
			t.Fatal("expected false when saved hash is empty")
		}
		if ShouldSkipAutoUpdate(AgentSettings{LastAutoUpdateSHA256: shaA}, "   ") {
			t.Fatal("expected false when target hash is empty")
		}
		if ShouldSkipAutoUpdate(AgentSettings{LastAutoUpdateSHA256: shaA}, shaB) {
			t.Fatal("expected false on distinct hashes")
		}
		mixedCase := "  0123456789ABCDEF0123456789abcdef0123456789ABCDEF0123456789abcdef \n"
		if !ShouldSkipAutoUpdate(AgentSettings{LastAutoUpdateSHA256: shaA}, mixedCase) {
			t.Fatal("expected true on matching hash with mixed case and whitespace")
		}
	})

	t.Run("record_and_rollback_auto_update", func(t *testing.T) {
		path := filepath.Join(t.TempDir(), "settings.json")
		if err := SaveSettingsTo(path, AgentSettings{AutoUpdate: false, LastAutoUpdateSHA256: "prev_sha"}); err != nil {
			t.Fatalf("initial SaveSettingsTo: %v", err)
		}

		if err := RecordAutoUpdateAppliedTo(path, "  APPLIED_SHA_99  ", " 6.41.10.1 "); err != nil {
			t.Fatalf("RecordAutoUpdateAppliedTo: %v", err)
		}
		rec := LoadSettingsFrom(path)
		if rec.AutoUpdate != false {
			t.Fatal("expected AutoUpdate preference preserved")
		}
		if rec.LastAutoUpdateSHA256 != "applied_sha_99" || rec.PendingUpdatedNoticeVersion != "6.41.10.1" {
			t.Fatalf("unexpected recorded state: %+v", rec)
		}

		if err := RollbackAutoUpdateAppliedTo(path, "  PREV_SHA  "); err != nil {
			t.Fatalf("RollbackAutoUpdateAppliedTo: %v", err)
		}
		rolled := LoadSettingsFrom(path)
		if rolled.AutoUpdate != false || rolled.LastAutoUpdateSHA256 != "prev_sha" || rolled.PendingUpdatedNoticeVersion != "" {
			t.Fatalf("unexpected rolled back state: %+v", rolled)
		}
	})

	t.Run("consume_pending_update_notice_oneshot_and_mismatch", func(t *testing.T) {
		path := filepath.Join(t.TempDir(), "settings.json")

		if err := RecordAutoUpdateAppliedTo(path, "sha_match", "v6.41.10.1"); err != nil {
			t.Fatalf("RecordAutoUpdateAppliedTo: %v", err)
		}
		if got := ConsumePendingUpdateNoticeFrom(path, "6.41.10.1"); got != "6.41.10.1" {
			t.Fatalf("expected '6.41.10.1', got %q", got)
		}
		if second := ConsumePendingUpdateNoticeFrom(path, "6.41.10.1"); second != "" {
			t.Fatalf("expected empty string on second consume, got %q", second)
		}

		if err := RecordAutoUpdateAppliedTo(path, "sha_mismatch", "6.41.11.1"); err != nil {
			t.Fatalf("RecordAutoUpdateAppliedTo mismatch: %v", err)
		}
		if got := ConsumePendingUpdateNoticeFrom(path, "6.41.10.1"); got != "" {
			t.Fatalf("expected empty string on version mismatch, got %q", got)
		}
		after := LoadSettingsFrom(path)
		if after.PendingUpdatedNoticeVersion != "" {
			t.Fatalf("expected pending notice purged after mismatch, got %q", after.PendingUpdatedNoticeVersion)
		}
	})
}

func TestCleanupOldBinaryAndKillPreviousInstances(t *testing.T) {
	if runtime.GOOS != "windows" {
		CleanupOldBinary()
		KillPreviousInstances()
		t.Skip("Windows-specific binary cleanup test")
	}

	t.Setenv("LOCALAPPDATA", t.TempDir())
	if err := os.MkdirAll(config.InstallDir(), 0o755); err != nil {
		t.Fatalf("MkdirAll InstallDir: %v", err)
	}

	installedExe := config.InstalledExePath()
	oldLegacy := installedExe + ".old"
	oldPID := installedExe + ".old.4242"

	for _, p := range []string{installedExe, oldLegacy, oldPID} {
		if err := os.WriteFile(p, []byte("dummy"), 0o600); err != nil {
			t.Fatalf("WriteFile(%s): %v", p, err)
		}
	}

	CleanupOldBinary()

	if _, err := os.Stat(oldLegacy); !os.IsNotExist(err) {
		t.Fatalf("expected %s to be removed, stat err=%v", oldLegacy, err)
	}
	if _, err := os.Stat(oldPID); !os.IsNotExist(err) {
		t.Fatalf("expected %s to be removed, stat err=%v", oldPID, err)
	}
	if _, err := os.Stat(installedExe); err != nil {
		t.Fatalf("expected %s to still exist: %v", installedExe, err)
	}

	KillPreviousInstances()
}
