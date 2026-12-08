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
	"strings"
	"testing"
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
