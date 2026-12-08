// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package ffmpegbin

import (
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"echo-desktop-agent/internal/config"
)

func makeGzippedPayload(t *testing.T, raw []byte) []byte {
	t.Helper()
	var buf bytes.Buffer
	gw := gzip.NewWriter(&buf)
	if _, err := gw.Write(raw); err != nil {
		t.Fatalf("gzip write failed: %v", err)
	}
	if err := gw.Close(); err != nil {
		t.Fatalf("gzip close failed: %v", err)
	}
	return buf.Bytes()
}

func TestExtractEmbeddedTo_EmptyPayload(t *testing.T) {
	dir := t.TempDir()
	_, err := extractEmbeddedTo(
		filepath.Join(dir, config.FFmpegExeName),
		filepath.Join(dir, config.FFmpegSHA256Name),
		nil,
	)
	if err == nil || !strings.Contains(err.Error(), "ffmpeg embarqué indisponible") {
		t.Fatalf("expected 'ffmpeg embarqué indisponible' error, got: %v", err)
	}
}

func TestExtractEmbeddedTo_ExtractCacheHitAndReextract(t *testing.T) {
	dir := t.TempDir()
	targetPath := filepath.Join(dir, "sub", config.FFmpegExeName)
	shaPath := filepath.Join(dir, "sub", config.FFmpegSHA256Name)

	rawPayload := []byte("MZ-fake-ffmpeg-binary-payload-v1")
	gzData := makeGzippedPayload(t, rawPayload)
	sum := sha256.Sum256(gzData)
	expectedHash := hex.EncodeToString(sum[:])

	// 1. Extraction initiale
	gotPath, err := extractEmbeddedTo(targetPath, shaPath, gzData)
	if err != nil {
		t.Fatalf("initial extraction failed: %v", err)
	}
	if gotPath != targetPath {
		t.Fatalf("unexpected target path: got %q want %q", gotPath, targetPath)
	}
	gotBin, err := os.ReadFile(targetPath)
	if err != nil {
		t.Fatalf("read targetPath failed: %v", err)
	}
	if !bytes.Equal(gotBin, rawPayload) {
		t.Fatalf("unexpected extracted payload: got %q want %q", gotBin, rawPayload)
	}
	gotSHA, err := os.ReadFile(shaPath)
	if err != nil {
		t.Fatalf("read shaPath failed: %v", err)
	}
	if strings.TrimSpace(string(gotSHA)) != expectedHash {
		t.Fatalf("unexpected sha256: got %q want %q", strings.TrimSpace(string(gotSHA)), expectedHash)
	}

	// 2. Cache hit sans réécriture : on écrit un marqueur dans targetPath tout en conservant le sha256.
	// Si le cache hit fonctionne, extractEmbeddedTo retourne sans écraser le marqueur.
	sentinel := []byte("cached-sentinel-no-rewrite")
	if err := os.WriteFile(targetPath, sentinel, 0o755); err != nil {
		t.Fatalf("write sentinel failed: %v", err)
	}
	gotPath, err = extractEmbeddedTo(targetPath, shaPath, gzData)
	if err != nil {
		t.Fatalf("cache hit call failed: %v", err)
	}
	if gotPath != targetPath {
		t.Fatalf("unexpected target path on cache hit: %q", gotPath)
	}
	afterCacheHit, err := os.ReadFile(targetPath)
	if err != nil {
		t.Fatalf("read after cache hit failed: %v", err)
	}
	if !bytes.Equal(afterCacheHit, sentinel) {
		t.Fatalf("expected cache hit without rewrite, but file was overwritten: %q", afterCacheHit)
	}

	// 3. Altération du fichier .sha256 -> ré-extraction forcée
	if err := os.WriteFile(shaPath, []byte("deadbeef\n"), 0o644); err != nil {
		t.Fatalf("corrupt sha256 failed: %v", err)
	}
	gotPath, err = extractEmbeddedTo(targetPath, shaPath, gzData)
	if err != nil {
		t.Fatalf("re-extraction failed: %v", err)
	}
	if gotPath != targetPath {
		t.Fatalf("unexpected target path after re-extract: %q", gotPath)
	}
	afterReextract, err := os.ReadFile(targetPath)
	if err != nil {
		t.Fatalf("read after re-extract failed: %v", err)
	}
	if !bytes.Equal(afterReextract, rawPayload) {
		t.Fatalf("expected restored payload after sha mismatch, got %q", afterReextract)
	}
	restoredSHA, err := os.ReadFile(shaPath)
	if err != nil {
		t.Fatalf("read restored sha failed: %v", err)
	}
	if strings.TrimSpace(string(restoredSHA)) != expectedHash {
		t.Fatalf("expected restored sha %q, got %q", expectedHash, strings.TrimSpace(string(restoredSHA)))
	}
}

func TestExtractEmbeddedTo_CorruptGzipCleansTmp(t *testing.T) {
	dir := t.TempDir()
	targetPath := filepath.Join(dir, config.FFmpegExeName)
	shaPath := filepath.Join(dir, config.FFmpegSHA256Name)

	// En-tête gzip valide suivi d'octets tronqués/corrompus pour déclencher l'erreur lors de io.Copy / Close.
	validGz := makeGzippedPayload(t, []byte("hello world ffmpeg payload"))
	corruptGz := append([]byte(nil), validGz[:len(validGz)-4]...)

	_, err := extractEmbeddedTo(targetPath, shaPath, corruptGz)
	if err == nil {
		t.Fatal("expected error for corrupt gzip stream")
	}

	if _, statErr := os.Stat(targetPath + ".tmp"); !os.IsNotExist(statErr) {
		t.Fatalf("expected .tmp file to be cleaned up, stat err=%v", statErr)
	}
	if _, statErr := os.Stat(targetPath); !os.IsNotExist(statErr) {
		t.Fatalf("expected target file not to exist after failed extraction, stat err=%v", statErr)
	}
}

func TestFindFFmpegWith_PriorityOrder(t *testing.T) {
	dir := t.TempDir()
	installedPath := filepath.Join(dir, "installed", config.FFmpegExeName)
	exeDir := filepath.Join(dir, "bindir")
	exePath := filepath.Join(exeDir, "EchoDesktopAgent.exe")
	adjacentPath := filepath.Join(exeDir, config.FFmpegExeName)
	pathBinary := filepath.Join(dir, "path", "ffmpeg.exe")

	if err := os.MkdirAll(filepath.Dir(installedPath), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(exeDir, 0o755); err != nil {
		t.Fatal(err)
	}

	// 1. Priorité 1 : binaire embarqué
	got, err := findFFmpegWith(
		func() bool { return true },
		func() (string, error) { return "embedded-extracted-path", nil },
		installedPath,
		func() (string, error) { return exePath, nil },
		func(string) (string, error) { return pathBinary, nil },
	)
	if err != nil || got != "embedded-extracted-path" {
		t.Fatalf("priority 1 failed: got=(%q, %v)", got, err)
	}

	// Prépare fichiers disque pour priorités 2 & 3
	if err := os.WriteFile(installedPath, []byte("installed"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(adjacentPath, []byte("adjacent"), 0o755); err != nil {
		t.Fatal(err)
	}

	// 2. Priorité 2 : installedPath prime sur adjacent et PATH
	got, err = findFFmpegWith(
		func() bool { return false },
		nil,
		installedPath,
		func() (string, error) { return exePath, nil },
		func(string) (string, error) { return pathBinary, nil },
	)
	if err != nil || got != installedPath {
		t.Fatalf("priority 2 failed: got=(%q, %v) want=%q", got, err, installedPath)
	}

	// 3. Priorité 3 : si installedPath vide (Size==0), adjacent prime sur PATH
	if err := os.WriteFile(installedPath, nil, 0o755); err != nil {
		t.Fatal(err)
	}
	got, err = findFFmpegWith(
		func() bool { return false },
		nil,
		installedPath,
		func() (string, error) { return exePath, nil },
		func(string) (string, error) { return pathBinary, nil },
	)
	if err != nil || got != adjacentPath {
		t.Fatalf("priority 3 failed: got=(%q, %v) want=%q", got, err, adjacentPath)
	}

	// 4. Priorité 4 : repli sur PATH si ni installé ni adjacent
	_ = os.Remove(installedPath)
	_ = os.Remove(adjacentPath)
	got, err = findFFmpegWith(
		func() bool { return false },
		nil,
		installedPath,
		func() (string, error) { return exePath, nil },
		func(string) (string, error) { return pathBinary, nil },
	)
	if err != nil || got != pathBinary {
		t.Fatalf("priority 4 failed: got=(%q, %v) want=%q", got, err, pathBinary)
	}

	// 5. Échec si aucune source disponible
	_, err = findFFmpegWith(
		func() bool { return false },
		nil,
		installedPath,
		func() (string, error) { return exePath, nil },
		func(string) (string, error) { return "", errors.New("not found") },
	)
	if err == nil {
		t.Fatal("expected error when no ffmpeg source is available")
	}
}
