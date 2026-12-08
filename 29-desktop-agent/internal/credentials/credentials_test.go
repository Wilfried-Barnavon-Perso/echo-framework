// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package credentials

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

func TestDPAPIRoundTripAndFileStorage(t *testing.T) {
	if runtime.GOOS != "windows" {
		t.Skip("DPAPI disponible uniquement sous Windows")
	}

	plain := []byte("secret-echo-desktop-token-payload")
	cipher, err := Protect(plain)
	if err != nil {
		t.Fatalf("Protect failed: %v", err)
	}
	if string(cipher) == string(plain) {
		t.Fatalf("Protect returned plaintext")
	}
	decrypted, err := Unprotect(cipher)
	if err != nil {
		t.Fatalf("Unprotect failed: %v", err)
	}
	if string(decrypted) != string(plain) {
		t.Fatalf("round-trip mismatch: got %q want %q", decrypted, plain)
	}

	tmpDir := t.TempDir()
	credPath := filepath.Join(tmpDir, "credentials.dpapi")
	want := StoredCredentials{
		Version:     1,
		WSURL:       "wss://echo.local/echo/v1/desktop/agent/connect",
		ExchangeURL: "https://echo.local/echo/v1/desktop/agent/exchange",
		DeviceID:    "desk_123",
		DeviceName:  "Win11-Dev",
		Token:       "ecd_v1.uid.desk_123.secret",
	}
	if err := SaveCredentials(credPath, want); err != nil {
		t.Fatalf("SaveCredentials failed: %v", err)
	}
	got, err := LoadCredentials(credPath)
	if err != nil {
		t.Fatalf("LoadCredentials failed: %v", err)
	}
	if got != want {
		t.Fatalf("loaded creds mismatch: got %+v want %+v", got, want)
	}
	if err := ClearCredentials(credPath); err != nil {
		t.Fatalf("ClearCredentials failed: %v", err)
	}
	if _, err := os.Stat(credPath); !os.IsNotExist(err) {
		t.Fatalf("expected credentials file to be deleted")
	}
	if err := ClearCredentials(credPath); err != nil {
		t.Fatalf("idempotent ClearCredentials failed: %v", err)
	}
}

func TestLoadPairingFileAndRemove(t *testing.T) {
	tmpDir := t.TempDir()
	p := filepath.Join(tmpDir, "echo-pairing.json")
	content := `{
  "version": 1,
  "ws_url": "wss://echo.example.com/echo/v1/desktop/agent/connect",
  "exchange_url": "https://echo.example.com/echo/v1/desktop/agent/exchange",
  "pairing_code": "ecp_v1.u1.desk_1.abc123",
  "device_id": "desk_1",
  "device_name": "Bureau",
  "expires_at": 1999999999
}`
	if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
		t.Fatalf("write pairing file: %v", err)
	}
	payload, err := LoadPairingFile(p)
	if err != nil {
		t.Fatalf("LoadPairingFile failed: %v", err)
	}
	if payload.DeviceID != "desk_1" || payload.PairingCode != "ecp_v1.u1.desk_1.abc123" {
		t.Fatalf("unexpected pairing payload: %+v", payload)
	}
	if err := os.Remove(p); err != nil {
		t.Fatalf("remove pairing file: %v", err)
	}
}

func TestParsePairURI(t *testing.T) {
	valid := "echo-desktop://pair?exchange_url=https%3A%2F%2Fecho.local%2Fecho%2Fv1%2Fdesktop%2Fagent%2Fexchange&code=ecp_v1.u1.d1.xyz"
	p, err := ParsePairURI(valid)
	if err != nil {
		t.Fatalf("ParsePairURI valid failed: %v", err)
	}
	if p.ExchangeURL != "https://echo.local/echo/v1/desktop/agent/exchange" || p.PairingCode != "ecp_v1.u1.d1.xyz" {
		t.Fatalf("unexpected parsed URI payload: %+v", p)
	}

	cases := []string{
		"https://echo.local/pair?exchange_url=https://a&code=ecp_v1.x",
		"echo-desktop://pair?exchange_url=https://a&code=bad_prefix",
		"echo-desktop://pair?exchange_url=https://a",
		"echo-desktop://pair?exchange_url=ftp://invalid&code=ecp_v1.x",
	}
	for _, raw := range cases {
		if _, err := ParsePairURI(raw); err == nil {
			t.Fatalf("expected error for invalid URI %q", raw)
		}
	}
}

func TestExchangePairingCode(t *testing.T) {
	var gotMethod string
	var gotBody map[string]string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotMethod = r.Method
		_ = json.NewDecoder(r.Body).Decode(&gotBody)
		if gotBody["pairing_code"] == "ecp_v1.u1.d1.expired" {
			w.WriteHeader(http.StatusUnauthorized)
			_, _ = w.Write([]byte(`{"detail":"Invalid pairing code"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{
			"device_id": "desk_abc",
			"name": "Workstation",
			"token": "ecd_v1.u1.desk_abc.secret",
			"ws_url": "wss://echo.local/echo/v1/desktop/agent/connect"
		}`))
	}))
	defer srv.Close()

	okPayload := PairingPayload{
		ExchangeURL: srv.URL,
		PairingCode: "ecp_v1.u1.d1.ok",
	}
	creds, err := ExchangePairingCode(context.Background(), okPayload, "Windows 11 amd64")
	if err != nil {
		t.Fatalf("ExchangePairingCode failed: %v", err)
	}
	if gotMethod != http.MethodPost {
		t.Fatalf("expected POST, got %s", gotMethod)
	}
	if gotBody["pairing_code"] != "ecp_v1.u1.d1.ok" || gotBody["os_info"] != "Windows 11 amd64" {
		t.Fatalf("unexpected request body: %+v", gotBody)
	}
	if creds.DeviceID != "desk_abc" || creds.Token != "ecd_v1.u1.desk_abc.secret" {
		t.Fatalf("unexpected creds: %+v", creds)
	}

	errPayload := PairingPayload{
		ExchangeURL: srv.URL,
		PairingCode: "ecp_v1.u1.d1.expired",
	}
	if _, err := ExchangePairingCode(context.Background(), errPayload, "Windows 11 amd64"); err == nil {
		t.Fatalf("expected error on HTTP 401")
	}
}
