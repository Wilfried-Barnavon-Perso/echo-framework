// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package tray

import (
	"context"

	"echo-desktop-agent/internal/protocol"
)

// Run bloque sur ctx.Done() hors Windows (mode headless uniquement).
func Run(ctx context.Context, _ *protocol.Client, _ func(input string) error) error {
	<-ctx.Done()
	return nil
}
