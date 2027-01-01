// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import type { SessionUser } from '$lib/types';
import { apiRequest } from '../http';

export async function getSessionUser(token = ''): Promise<SessionUser> {
	return apiRequest<SessionUser>(`${WEBUI_API_BASE_URL}/auths/`, {
		method: 'GET',
		token
	});
}

export async function userSignIn(email: string, password: string): Promise<SessionUser> {
	return apiRequest<SessionUser>(`${WEBUI_API_BASE_URL}/auths/signin`, {
		method: 'POST',
		json: { email, password }
	});
}

export async function userSignUp(
	name: string,
	email: string,
	password: string,
	profileImageUrl = '/user.png'
): Promise<SessionUser> {
	return apiRequest<SessionUser>(`${WEBUI_API_BASE_URL}/auths/signup`, {
		method: 'POST',
		json: { name, email, password, profile_image_url: profileImageUrl }
	});
}

export async function userSignOut(): Promise<{ status: boolean }> {
	return apiRequest<{ status: boolean }>(`${WEBUI_API_BASE_URL}/auths/signout`, {
		method: 'POST'
	});
}

export async function ldapUserSignIn(user: string, password: string): Promise<SessionUser> {
	return apiRequest<SessionUser>(`${WEBUI_API_BASE_URL}/auths/ldap`, {
		method: 'POST',
		json: { user, password }
	});
}

export async function authorizeLoopbackSession(
	sessionId: string,
	token = ''
): Promise<{ redirect_uri: string }> {
	return apiRequest<{ redirect_uri: string }>(
		`${WEBUI_API_BASE_URL}/auths/sessions/${encodeURIComponent(sessionId)}/authorize`,
		{
			method: 'POST',
			token
		}
	);
}

export async function getApiKey(token = ''): Promise<{ api_key: string | null }> {
	return apiRequest<{ api_key: string | null }>(`${WEBUI_API_BASE_URL}/auths/api_key`, {
		method: 'GET',
		token
	});
}
