// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import type { MfaEnrollResponse, MfaStatus, SessionUser } from '$lib/types';
import { apiRequest } from '../http';

const MFA_BASE = `${WEBUI_API_BASE_URL}/auths/mfa`;

export async function getMfaStatus(token = ''): Promise<MfaStatus> {
	return apiRequest<MfaStatus>(`${MFA_BASE}/status`, { method: 'GET', token });
}

export async function requestMfaChallenge(token = ''): Promise<Record<string, unknown>> {
	return apiRequest<Record<string, unknown>>(`${MFA_BASE}/challenge`, {
		method: 'POST',
		token
	});
}

export async function startMfaEnroll(token = ''): Promise<MfaEnrollResponse> {
	return apiRequest<MfaEnrollResponse>(`${MFA_BASE}/enroll/start`, {
		method: 'POST',
		token
	});
}

export async function confirmMfaEnroll(
	code: string,
	token = ''
): Promise<{ enabled?: boolean; recovery_codes?: string[]; [key: string]: unknown }> {
	return apiRequest(`${MFA_BASE}/enroll/confirm`, {
		method: 'POST',
		token,
		json: { code }
	});
}

export async function verifyMfaChallenge(
	code: string,
	token = ''
): Promise<SessionUser & { verified?: boolean }> {
	return apiRequest(`${MFA_BASE}/verify`, {
		method: 'POST',
		token,
		json: { code }
	});
}

export async function replaceMfaAuthenticator(
	code: string,
	token = ''
): Promise<MfaEnrollResponse> {
	return apiRequest<MfaEnrollResponse>(`${MFA_BASE}/replace`, {
		method: 'POST',
		token,
		json: { code }
	});
}

export async function regenerateMfaRecoveryCodes(
	code: string,
	token = ''
): Promise<{ recovery_codes: string[] }> {
	return apiRequest<{ recovery_codes: string[] }>(`${MFA_BASE}/recovery/codes`, {
		method: 'POST',
		token,
		json: { code }
	});
}

export async function recoverMfaChallenge(
	recoveryCode: string,
	token = ''
): Promise<SessionUser & { verified?: boolean }> {
	return apiRequest(`${MFA_BASE}/recover`, {
		method: 'POST',
		token,
		json: { recovery_code: recoveryCode }
	});
}
