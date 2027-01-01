// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { IconName } from '$lib/components/icons/Icon.svelte';

const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp', 'avif']);
const LINK_EXTS = new Set(['url', 'webloc', 'lnk']);
const CODE_EXTS = new Set(['ts', 'js', 'py', 'rs', 'go', 'java', 'c', 'cpp', 'html', 'css', 'svelte', 'vue', 'json', 'yaml', 'yml', 'sql', 'sh', 'ps1']);

export function getFileIconName(filename?: string, contentType?: string): IconName {
	const clean = (filename || '').toLowerCase();
	const ext = clean.includes('.') ? clean.split('.').pop() ?? '' : '';
	const mime = (contentType || '').toLowerCase();

	if (mime.startsWith('image/') || IMAGE_EXTS.has(ext)) return 'monitor';
	if (LINK_EXTS.has(ext)) return 'link';
	if (CODE_EXTS.has(ext) || mime === 'application/json') return 'sparkles';
	return 'file';
}
