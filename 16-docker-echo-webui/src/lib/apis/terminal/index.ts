// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { ECHO_API_BASE_URL } from '$lib/constants';

export interface TerminalConnection {
	selector: string;
	baseUrl: string;
	readonly key: string;
	system: boolean;
}

export interface TerminalSessionSummary {
	id: string;
	status?: string;
	name?: string;
	mode?: 'local' | 'ssh' | 'windows';
	account_id?: string | null;
	target?: string | null;
	agent_locked?: boolean;
	[key: string]: unknown;
}

export class TerminalRequestError extends Error {
	readonly status: number;

	constructor(message: string, status: number) {
		super(message);
		this.name = 'TerminalRequestError';
		this.status = status;
	}
}

export const createEchoTerminalConnection = (selector = 'echo-terminals'): TerminalConnection => ({
	selector,
	baseUrl: `${ECHO_API_BASE_URL}/terminals`,
	get key() {
		return typeof localStorage === 'undefined' ? '' : (localStorage.getItem('token') ?? '');
	},
	system: true
});

export async function terminalRequest<T>(
	connection: Pick<TerminalConnection, 'baseUrl' | 'key'>,
	chatId: string | null,
	path: string,
	options: RequestInit = {}
): Promise<T> {
	const headers = new Headers(options.headers);
	const token = connection.key.trim();
	if (token && !headers.has('Authorization')) {
		headers.set('Authorization', `Bearer ${token}`);
	}
	if (chatId && !headers.has('X-Session-Id')) {
		headers.set('X-Session-Id', chatId);
	}
	const response = await fetch(`${connection.baseUrl.replace(/\/$/, '')}${path}`, {
		...options,
		headers
	});
	if (!response.ok) {
		const body = await response.json().catch(() => null);
		const detail =
			typeof body?.detail === 'string'
				? body.detail
				: typeof body?.error === 'string'
					? body.error
					: `Terminal request failed (${response.status})`;
		throw new TerminalRequestError(detail, response.status);
	}
	if (response.status === 204) {
		return undefined as T;
	}
	return (await response.json()) as T;
}

export const getTerminalSession = (
	connection: Pick<TerminalConnection, 'baseUrl' | 'key'>,
	chatId: string | null,
	sessionId: string,
	signal?: AbortSignal
): Promise<TerminalSessionSummary> =>
	terminalRequest<TerminalSessionSummary>(
		connection,
		chatId,
		`/api/terminals/${encodeURIComponent(sessionId)}`,
		{ method: 'GET', signal }
	);

export const createTerminalSession = (
	connection: Pick<TerminalConnection, 'baseUrl' | 'key'>,
	chatId: string | null,
	payload?: Record<string, unknown>,
	signal?: AbortSignal
): Promise<TerminalSessionSummary> =>
	terminalRequest<TerminalSessionSummary>(connection, chatId, '/api/terminals', {
		method: 'POST',
		headers: payload ? { 'Content-Type': 'application/json' } : undefined,
		body: payload ? JSON.stringify(payload) : undefined,
		signal
	});

export const deleteTerminalSession = (
	connection: Pick<TerminalConnection, 'baseUrl' | 'key'>,
	chatId: string | null,
	sessionId: string,
	signal?: AbortSignal
): Promise<{ status?: string; id?: string } | void> =>
	terminalRequest<{ status?: string; id?: string } | void>(
		connection,
		chatId,
		`/api/terminals/${encodeURIComponent(sessionId)}`,
		{ method: 'DELETE', signal }
	);
