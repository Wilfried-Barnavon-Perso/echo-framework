// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package ffmpegbin

import (
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"

	"echo-desktop-agent/internal/config"
)

var extractMu sync.Mutex

// HasEmbedded indique si un binaire ffmpeg.exe compressé est embarqué dans l'exécutable.
func HasEmbedded() bool {
	return len(embeddedFFmpegGZ) > 0
}

// EnsureExtracted extrait de manière atomique et idempotente le binaire ffmpeg.exe embarqué.
func EnsureExtracted() (string, error) {
	extractMu.Lock()
	defer extractMu.Unlock()
	return extractEmbeddedTo(config.FFmpegPath(), config.FFmpegSHA256Path(), embeddedFFmpegGZ)
}

func extractEmbeddedTo(targetPath, shaPath string, gzData []byte) (string, error) {
	if len(gzData) == 0 {
		return "", errors.New("embedded ffmpeg unavailable")
	}

	sum := sha256.Sum256(gzData)
	expectedHash := hex.EncodeToString(sum[:])

	if info, err := os.Stat(targetPath); err == nil && !info.IsDir() && info.Size() > 0 {
		if rawSHA, shaErr := os.ReadFile(shaPath); shaErr == nil {
			if strings.TrimSpace(string(rawSHA)) == expectedHash {
				return targetPath, nil
			}
		}
	}

	if err := os.MkdirAll(filepath.Dir(targetPath), 0o755); err != nil {
		return "", fmt.Errorf("failed to create ffmpeg directory: %w", err)
	}

	gr, err := gzip.NewReader(bytes.NewReader(gzData))
	if err != nil {
		return "", fmt.Errorf("failed to open ffmpeg gzip stream: %w", err)
	}

	tmpPath := targetPath + ".tmp"
	cleanupTmp := true
	defer func() {
		if cleanupTmp {
			_ = os.Remove(tmpPath)
		}
	}()

	out, err := os.OpenFile(tmpPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o755)
	if err != nil {
		_ = gr.Close()
		return "", fmt.Errorf("failed to create temporary ffmpeg file: %w", err)
	}

	if _, err := io.Copy(out, gr); err != nil {
		_ = out.Close()
		_ = gr.Close()
		return "", fmt.Errorf("failed to decompress ffmpeg: %w", err)
	}
	if err := gr.Close(); err != nil {
		_ = out.Close()
		return "", fmt.Errorf("failed to close ffmpeg gzip stream: %w", err)
	}
	if err := out.Sync(); err != nil {
		_ = out.Close()
		return "", fmt.Errorf("failed to sync ffmpeg to disk: %w", err)
	}
	if err := out.Close(); err != nil {
		return "", fmt.Errorf("failed to close temporary ffmpeg file: %w", err)
	}

	if err := os.Rename(tmpPath, targetPath); err != nil {
		// Sous Windows, Rename échoue si la destination existe déjà.
		if _, statErr := os.Stat(targetPath); statErr == nil {
			if rmErr := os.Remove(targetPath); rmErr != nil {
				return "", fmt.Errorf("failed to remove previous ffmpeg: %w", rmErr)
			}
			if retryErr := os.Rename(tmpPath, targetPath); retryErr != nil {
				return "", fmt.Errorf("failed to replace ffmpeg: %w", retryErr)
			}
		} else {
			return "", fmt.Errorf("failed to rename ffmpeg: %w", err)
		}
	}
	cleanupTmp = false

	if err := os.WriteFile(shaPath, []byte(expectedHash+"\n"), 0o644); err != nil {
		return "", fmt.Errorf("failed to write ffmpeg sha256 marker: %w", err)
	}

	return targetPath, nil
}

// FindFFmpeg résout le chemin du binaire ffmpeg selon la priorité :
// 1. embarqué, 2. installé dans %LOCALAPPDATA%\ECHO\DesktopAgent,
// 3. adjacent à l'exécutable, 4. PATH système.
func FindFFmpeg() (string, error) {
	return findFFmpegWith(
		HasEmbedded,
		EnsureExtracted,
		config.FFmpegPath(),
		os.Executable,
		exec.LookPath,
	)
}

func findFFmpegWith(
	hasEmbedded func() bool,
	ensureExtracted func() (string, error),
	installedPath string,
	executableFn func() (string, error),
	lookPathFn func(string) (string, error),
) (string, error) {
	if hasEmbedded != nil && hasEmbedded() {
		return ensureExtracted()
	}

	if isNonEmptyFile(installedPath) {
		return installedPath, nil
	}

	if executableFn != nil {
		if exe, err := executableFn(); err == nil && exe != "" {
			adjacent := filepath.Join(filepath.Dir(exe), config.FFmpegExeName)
			if isNonEmptyFile(adjacent) {
				return adjacent, nil
			}
		}
	}

	if lookPathFn != nil {
		if p, err := lookPathFn("ffmpeg"); err == nil && p != "" {
			return p, nil
		}
	}

	return "", errors.New("ffmpeg not found (embedded, local, adjacent, or PATH)")
}

func isNonEmptyFile(path string) bool {
	if path == "" {
		return false
	}
	info, err := os.Stat(path)
	return err == nil && !info.IsDir() && info.Size() > 0
}
