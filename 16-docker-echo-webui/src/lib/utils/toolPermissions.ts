// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const TOOL_PERMISSION_MODES = ['full', 'ask', 'auto'] as const;

export type ToolPermissionMode = (typeof TOOL_PERMISSION_MODES)[number];

const LABEL_KEYS: Record<ToolPermissionMode, string> = {
	full: 'echo.composer.tool_permission_full',
	ask: 'echo.composer.tool_permission_ask',
	auto: 'echo.composer.tool_permission_auto'
};

export function normalizeToolPermissionMode(
	value: unknown,
	fallback: ToolPermissionMode = 'auto'
): ToolPermissionMode {
	if (typeof value === 'string') {
		const normalized = value.trim().toLowerCase();
		if ((TOOL_PERMISSION_MODES as readonly string[]).includes(normalized)) {
			return normalized as ToolPermissionMode;
		}
	}
	return fallback;
}

export function getToolPermissionLabelKey(mode: ToolPermissionMode): string {
	return LABEL_KEYS[mode] ?? LABEL_KEYS.auto;
}
