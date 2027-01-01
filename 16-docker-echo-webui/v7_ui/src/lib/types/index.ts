// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { SOVEREIGN_THEMES } from '$lib/constants';

export type SovereignTheme = (typeof SOVEREIGN_THEMES)[number];

export type WorkspaceSection =
	| 'prompts'
	| 'skills'
	| 'metaArtifacts'
	| 'vault'
	| 'desktop'
	| 'archived';

export interface EchoHostUser {
	id: string;
	name?: string;
	email?: string;
	role: 'admin' | 'user' | 'pending' | string;
	profile_image_url?: string;
	gender?: string;
	permissions?: {
		features?: { automations?: boolean; calendar?: boolean; [key: string]: unknown };
		chat?: { export?: boolean; [key: string]: unknown };
		[key: string]: unknown;
	};
	[key: string]: unknown;
}

export interface SessionUser extends EchoHostUser {
	token?: string;
	expires_at?: number | null;
	mfa_required?: boolean;
	mfa_verified?: boolean;
	challenge_token?: string;
}

export interface EchoHostConfig {
	status?: boolean;
	name?: string;
	version?: string;
	default_locale?: string;
	default_models?: string | null;
	oauth?: {
		providers?: Record<string, string>;
		[key: string]: unknown;
	};
	features?: {
		auth?: boolean;
		auth_trusted_header?: boolean;
		enable_signup?: boolean;
		enable_login_form?: boolean;
		enable_ldap?: boolean;
		enable_mfa?: boolean;
		enable_automations?: boolean;
		enable_calendar?: boolean;
		enable_channels?: boolean;
		enable_api_keys?: boolean;
		enable_web_search?: boolean;
		[key: string]: unknown;
	};
	ui?: {
		visibility?: Record<string, boolean>;
		[key: string]: unknown;
	};
	[key: string]: unknown;
}

export interface EchoHostSettings {
	echoCurrency?: string;
	ctrlEnterToSend?: boolean;
	richTextInput?: boolean;
	showFormattingToolbar?: boolean;
	renderMarkdownInAssistantMessages?: boolean;
	renderMarkdownInUserMessages?: boolean;
	highContrastMode?: boolean;
	textScale?: number;
	fontFamily?: string;
	[key: string]: unknown;
}

export interface Banner {
	id: string;
	type: string;
	title?: string;
	content: string;
	dismissible?: boolean;
	timestamp?: number;
}

export interface ChatListItem {
	id: string;
	title?: string;
	updated_at?: number;
	created_at?: number;
	last_read_at?: number;
	folder_id?: string | null;
	pinned?: boolean;
	archived?: boolean;
	active?: boolean;
	pending_approval?: boolean;
	[key: string]: unknown;
}

export interface FolderItem {
	id: string;
	name: string;
	parent_id?: string | null;
	is_expanded?: boolean;
	unread_count?: number;
	meta?: Record<string, unknown>;
	[key: string]: unknown;
}

export interface ModelItem {
	id: string;
	name?: string;
	info?: { meta?: { hidden?: boolean; [key: string]: unknown }; [key: string]: unknown };
	[key: string]: unknown;
}

export interface ToolItem {
	id: string;
	name?: string;
	meta?: Record<string, unknown>;
	[key: string]: unknown;
}

export interface TagItem {
	name: string;
}

export interface InboxNotification {
	id: string;
	type: string;
	title?: string;
	body?: string;
	object_type?: string;
	object_id?: string;
	read?: boolean;
	created_at_ns?: number;
	meta?: Record<string, unknown>;
	[key: string]: unknown;
}

export interface InboxPage {
	items: InboxNotification[];
	next_cursor: string | null;
	unseen_count?: number;
}

export interface MfaStatus {
	enabled: boolean;
	required?: boolean;
	verified?: boolean;
	recovery_codes_remaining?: number;
	[key: string]: unknown;
}

export interface MfaEnrollResponse {
	secret?: string;
	otpauth_uri?: string;
	qr_code?: string;
	recovery_codes?: string[];
	[key: string]: unknown;
}

export type VersionInfo = {
	version: string;
	ui_version?: string;
	echo_version?: string;
	deployment_id?: string;
};
