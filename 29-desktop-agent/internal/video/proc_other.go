// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package video

import "os/exec"

func configureHiddenCmd(_ *exec.Cmd) {}
