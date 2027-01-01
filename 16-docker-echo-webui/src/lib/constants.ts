// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const APP_NAME = 'ECHO-UI';

export const WEBUI_HOSTNAME = '';
export const WEBUI_BASE_URL = '';
export const WEBUI_API_BASE_URL = `${WEBUI_BASE_URL}/api/v1`;
export const AUDIO_API_BASE_URL = `${WEBUI_BASE_URL}/api/v1/audio`;
export const ECHO_API_BASE_URL = `${WEBUI_BASE_URL}/echo/v1`;

export const WEBUI_VERSION = APP_VERSION;
export const WEBUI_BUILD_HASH = APP_BUILD_HASH;
export const WEBUI_BUILD_CHANNEL = APP_BUILD_CHANNEL;

export const ECHO_IFRAME_SANDBOX =
	'allow-scripts allow-downloads allow-forms allow-modals allow-popups';

export const SOVEREIGN_THEMES = ['system', 'light', 'dark', 'oled-dark'] as const;

export const SHELL_LIMITS = {
	keepAliveMs: 120_000,
	splashMinMs: 1_500,
	versionPollMs: 60_000,
	inboxPageSize: 20,
	pastedTextCharLimit: 1_000
} as const;

export const CHAT_LIMITS = {
	windowMaxMessages: 80,
	eagerDetailsTail: 8,
	pageStep: 8,
	resultPreviewChars: 10_000,
	lazyDetailsBatchMax: 50,
	taskMaxIndentDepth: 4
} as const;

export const SUPPORTED_FILE_TYPE = [
	'application/epub+zip',
	'application/pdf',
	'text/plain',
	'text/csv',
	'text/xml',
	'text/html',
	'text/x-python',
	'text/css',
	'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
	'application/vnd.oasis.opendocument.text',
	'application/vnd.oasis.opendocument.spreadsheet',
	'application/vnd.oasis.opendocument.presentation',
	'application/octet-stream',
	'application/x-javascript',
	'text/markdown',
	'audio/mpeg',
	'audio/wav',
	'audio/ogg',
	'audio/x-m4a'
] as const;

export const SUPPORTED_FILE_EXTENSIONS = [
	'md', 'rst', 'go', 'py', 'java', 'sh', 'bat', 'ps1', 'cmd', 'js', 'ts', 'css',
	'cpp', 'hpp', 'h', 'c', 'cs', 'htm', 'html', 'sql', 'log', 'ini', 'pl', 'pm',
	'r', 'dart', 'dockerfile', 'env', 'php', 'hs', 'hsc', 'lua', 'nginxconf', 'conf',
	'm', 'mm', 'plsql', 'perl', 'rb', 'rs', 'db2', 'scala', 'bash', 'swift', 'vue',
	'svelte', 'doc', 'docx', 'odt', 'pdf', 'csv', 'txt', 'xls', 'xlsx', 'ods',
	'pptx', 'ppt', 'odp', 'msg'
] as const;

export const DEFAULT_CAPABILITIES = {
	file_context: undefined as boolean | undefined,
	vision: true,
	file_upload: true,
	web_search: true,
	image_generation: true,
	code_interpreter: true,
	terminal: true,
	citations: true,
	status_updates: true,
	usage: undefined as boolean | undefined,
	memory: true,
	builtin_tools: true
} as const;
