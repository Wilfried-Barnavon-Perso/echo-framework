// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows && embed_ffmpeg

package ffmpegbin

import _ "embed"

//go:embed ffmpeg.exe.gz
var embeddedFFmpegGZ []byte
