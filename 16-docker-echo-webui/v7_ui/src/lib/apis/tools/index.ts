// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { apiRequest } from '../http';
import type { ToolItem } from '$lib/types';

const TOOLS_BASE = `${WEBUI_API_BASE_URL}/tools`;

export interface ValvePropertyInput {
	type?: string;
	placeholder?: string;
	options?: Array<string | { value: string; label?: string }>;
	[key: string]: unknown;
}

export interface ValvePropertySpec {
	title?: string;
	description?: string;
	type?: string;
	default?: unknown;
	enum?: string[];
	hidden?: boolean;
	input?: ValvePropertyInput;
	items?: { type?: string; enum?: string[]; [key: string]: unknown };
	anyOf?: Array<{ type?: string; [key: string]: unknown }>;
	[key: string]: unknown;
}

export interface ValvesSpec {
	title?: string;
	type?: string;
	required?: string[];
	properties?: Record<string, ValvePropertySpec>;
	[key: string]: unknown;
}

export type ValvesValues = Record<string, unknown>;

export async function getTools(token = ''): Promise<ToolItem[]> {
	return apiRequest<ToolItem[]>(`${TOOLS_BASE}/`, {
		method: 'GET',
		token
	});
}

export async function getToolById(token: string, id: string): Promise<ToolItem | null> {
	return apiRequest<ToolItem | null>(`${TOOLS_BASE}/id/${encodeURIComponent(id)}`, {
		method: 'GET',
		token
	});
}

export async function getToolUserValves(
	token: string,
	id: string
): Promise<ValvesValues | null> {
	return apiRequest<ValvesValues | null>(
		`${TOOLS_BASE}/id/${encodeURIComponent(id)}/valves/user`,
		{ method: 'GET', token }
	);
}

export async function getToolUserValvesSpec(
	token: string,
	id: string
): Promise<ValvesSpec | null> {
	return apiRequest<ValvesSpec | null>(
		`${TOOLS_BASE}/id/${encodeURIComponent(id)}/valves/user/spec`,
		{ method: 'GET', token }
	);
}

export async function updateToolUserValves(
	token: string,
	id: string,
	valves: ValvesValues
): Promise<ValvesValues | null> {
	return apiRequest<ValvesValues | null>(
		`${TOOLS_BASE}/id/${encodeURIComponent(id)}/valves/user/update`,
		{ method: 'POST', token, json: valves }
	);
}
