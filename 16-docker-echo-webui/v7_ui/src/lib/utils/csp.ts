// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export function injectCsp(html: string, csp: string): string {
	if (!csp) return html;
	const escaped = csp.replace(/"/g, '&quot;');
	return `<meta http-equiv="Content-Security-Policy" content="${escaped}">${html}`;
}
