// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_BASE_URL } from '$lib/constants';

const PLACEHOLDER_IMAGE = '/static/favicon.png';

export function safeImageUrl(url: string, allowExternal = false): string {
	if (!url) {
		return `${WEBUI_BASE_URL}${PLACEHOLDER_IMAGE}`;
	}
	if (
		(WEBUI_BASE_URL && url.startsWith(WEBUI_BASE_URL)) ||
		url.startsWith('https://www.gravatar.com/avatar/') ||
		(typeof location !== 'undefined' && url.startsWith(`blob:${location.origin}/`)) ||
		(allowExternal && /^https?:\/\//i.test(url)) ||
		url.startsWith('data:image/') ||
		url.startsWith('/')
	) {
		return url;
	}
	return `${WEBUI_BASE_URL}${PLACEHOLDER_IMAGE}`;
}
