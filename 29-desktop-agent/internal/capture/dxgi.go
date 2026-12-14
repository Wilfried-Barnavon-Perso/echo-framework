// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package capture

import "strings"

// dxgiOutputInfo décrit un output DXGI énuméré sur l'adaptateur principal.
type dxgiOutputInfo struct {
	Index  int
	Name   string
	Left   int
	Top    int
	Width  int
	Height int
}

// matchDXGIOutput associe un MonitorInfo à son index d'output DXGI.
// Priorité à la géométrie exacte (Left, Top, Width, Height), puis repli sur le nom GDI.
func matchDXGIOutput(mon MonitorInfo, outputs []dxgiOutputInfo) (int, bool) {
	for _, o := range outputs {
		if o.Left == mon.Left && o.Top == mon.Top && o.Width == mon.Width && o.Height == mon.Height {
			return o.Index, true
		}
	}
	if mon.Name != "" {
		for _, o := range outputs {
			if strings.EqualFold(o.Name, mon.Name) {
				return o.Index, true
			}
		}
	}
	return 0, false
}
