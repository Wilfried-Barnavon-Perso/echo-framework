// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package assets

import _ "embed"

// TrayLogoPNG contient le logo ECHO 32x32 RGBA pour le System Tray.
//
//go:embed echo-tray.png
var TrayLogoPNG []byte

// AppIconICO contient l'icône multi-tailles de l'application Windows.
//
//go:embed echo-desktop.ico
var AppIconICO []byte
