// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { apiRequest } from '../http';
import type { ValvesSpec, ValvesValues } from '../tools';

const FUNCTIONS_BASE = `${WEBUI_API_BASE_URL}/functions`;

export interface FunctionItem {
	id: string;
	name?: string;
	type?: string;
	is_active?: boolean;
	is_global?: boolean;
	meta?: Record<string, unknown>;
	[key: string]: unknown;
}

export async function getFunctions(token = ''): Promise<FunctionItem[]> {
	return apiRequest<FunctionItem[]>(`${FUNCTIONS_BASE}/`, {
		method: 'GET',
		token
	});
}

export async function getFunctionById(token: string, id: string): Promise<FunctionItem | null> {
	return apiRequest<FunctionItem | null>(`${FUNCTIONS_BASE}/id/${encodeURIComponent(id)}`, {
		method: 'GET',
		token
	});
}

export async function getFunctionValves(
	token: string,
	id: string
): Promise<ValvesValues | null> {
	return apiRequest<ValvesValues | null>(
		`${FUNCTIONS_BASE}/id/${encodeURIComponent(id)}/valves`,
		{ method: 'GET', token }
	);
}

export async function getFunctionValvesSpec(
	token: string,
	id: string
): Promise<ValvesSpec | null> {
	return apiRequest<ValvesSpec | null>(
		`${FUNCTIONS_BASE}/id/${encodeURIComponent(id)}/valves/spec`,
		{ method: 'GET', token }
	);
}

export async function updateFunctionValves(
	token: string,
	id: string,
	valves: ValvesValues
): Promise<ValvesValues | null> {
	return apiRequest<ValvesValues | null>(
		`${FUNCTIONS_BASE}/id/${encodeURIComponent(id)}/valves/update`,
		{ method: 'POST', token, json: valves }
	);
}

export async function getUserValvesById(
	token: string,
	id: string
): Promise<ValvesValues | null> {
	return apiRequest<ValvesValues | null>(
		`${FUNCTIONS_BASE}/id/${encodeURIComponent(id)}/valves/user`,
		{ method: 'GET', token }
	);
}

export async function getUserValvesSpecById(
	token: string,
	id: string
): Promise<ValvesSpec | null> {
	return apiRequest<ValvesSpec | null>(
		`${FUNCTIONS_BASE}/id/${encodeURIComponent(id)}/valves/user/spec`,
		{ method: 'GET', token }
	);
}

export async function updateUserValvesById(
	token: string,
	id: string,
	valves: ValvesValues
): Promise<ValvesValues | null> {
	return apiRequest<ValvesValues | null>(
		`${FUNCTIONS_BASE}/id/${encodeURIComponent(id)}/valves/user/update`,
		{ method: 'POST', token, json: valves }
	);
}
