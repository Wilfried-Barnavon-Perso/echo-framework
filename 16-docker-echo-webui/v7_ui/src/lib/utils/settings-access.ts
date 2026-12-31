// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import type { EchoHostConfig, EchoHostUser } from '$lib/types';

export interface SettingsAccessContext {
	user?: EchoHostUser | null;
	config?: EchoHostConfig | null;
}

const getChatPerm = (user: EchoHostUser | null | undefined, key: string, fallback = true): boolean => {
	const perms = user?.permissions?.chat;
	if (!perms || typeof perms !== 'object') return fallback;
	const value = perms[key];
	return typeof value === 'boolean' ? value : fallback;
};

const getFeaturePerm = (
	user: EchoHostUser | null | undefined,
	key: string,
	fallback = false
): boolean => {
	const perms = user?.permissions?.features;
	if (!perms || typeof perms !== 'object') return fallback;
	const value = perms[key];
	return typeof value === 'boolean' ? value : fallback;
};

export const isSettingsAdmin = ({ user }: SettingsAccessContext): boolean =>
	user?.role === 'admin';

export const canEditSystemPrompt = ({ user }: SettingsAccessContext): boolean =>
	user?.role === 'admin' || (getChatPerm(user, 'controls') && getChatPerm(user, 'system_prompt'));

export const canEditParameters = ({ user }: SettingsAccessContext): boolean =>
	user?.role === 'admin' || (getChatPerm(user, 'controls') && getChatPerm(user, 'params'));

export const canManageChats = (
	{ user }: SettingsAccessContext,
	action: 'import' | 'export' | 'delete'
): boolean => user?.role === 'admin' || getChatPerm(user, action);

export const canUseApiKeys = ({ user, config }: SettingsAccessContext): boolean =>
	(config?.features?.enable_api_keys ?? true) &&
	(user?.role === 'admin' || getFeaturePerm(user, 'api_keys', false));

export const canUseTemporaryChats = ({ user }: SettingsAccessContext): boolean =>
	user?.role === 'admin' || getChatPerm(user, 'temporary', false);

export const canUseChannels = ({ user, config }: SettingsAccessContext): boolean =>
	Boolean(config?.features?.enable_channels) &&
	(user?.role === 'admin' || getFeaturePerm(user, 'channels', true));

export const canUseCalls = ({ user }: SettingsAccessContext): boolean =>
	user?.role === 'admin' || getChatPerm(user, 'call', true);

export const canUseWebSearch = ({ user, config }: SettingsAccessContext): boolean =>
	Boolean(config?.features?.enable_web_search) &&
	(user?.role === 'admin' || getFeaturePerm(user, 'web_search', false));

export const canRegenerateResponses = ({ user }: SettingsAccessContext): boolean =>
	user?.role === 'admin' || getChatPerm(user, 'regenerate_response', true);
