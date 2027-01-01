// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export class ApiError extends Error {
	readonly status: number;
	readonly detail: unknown;

	constructor(message: string, status: number, detail?: unknown) {
		super(message);
		this.name = 'ApiError';
		this.status = status;
		this.detail = detail;
	}
}

export function buildAuthHeaders(
	token?: string,
	extra?: HeadersInit,
	hasJsonBody = false
): Headers {
	const headers = new Headers(extra);
	if (!headers.has('Accept')) {
		headers.set('Accept', 'application/json');
	}
	if (hasJsonBody && !headers.has('Content-Type')) {
		headers.set('Content-Type', 'application/json');
	}
	if (token && !headers.has('Authorization')) {
		headers.set('Authorization', `Bearer ${token}`);
	}
	return headers;
}

export interface ApiRequestOptions extends Omit<RequestInit, 'body'> {
	token?: string;
	json?: unknown;
	body?: BodyInit | null;
}

async function parseErrorDetail(res: Response): Promise<{ message: string; detail: unknown }> {
	const contentType = res.headers.get('content-type') || '';
	if (contentType.includes('application/json')) {
		try {
			const data = await res.json();
			const message =
				typeof data?.detail === 'string'
					? data.detail
					: typeof data?.error === 'string'
						? data.error
						: typeof data?.message === 'string'
							? data.message
							: `HTTP ${res.status}`;
			return { message, detail: data };
		} catch {
			return { message: `HTTP ${res.status}`, detail: null };
		}
	}
	try {
		const text = await res.text();
		return { message: text.trim() || `HTTP ${res.status}`, detail: text };
	} catch {
		return { message: `HTTP ${res.status}`, detail: null };
	}
}

export async function apiRequest<T>(url: string, options: ApiRequestOptions = {}): Promise<T> {
	const { token, json, body, headers: extraHeaders, ...rest } = options;
	const hasJson = json !== undefined;
	const resolvedBody: BodyInit | null | undefined = hasJson ? JSON.stringify(json) : body;
	const res = await fetch(url, {
		credentials: rest.credentials ?? 'include',
		...rest,
		headers: buildAuthHeaders(token, extraHeaders, hasJson),
		body: resolvedBody
	});

	if (!res.ok) {
		const { message, detail } = await parseErrorDetail(res);
		throw new ApiError(message, res.status, detail);
	}

	if (res.status === 204) {
		return undefined as T;
	}
	const contentType = res.headers.get('content-type') || '';
	if (contentType.includes('application/json')) {
		return (await res.json()) as T;
	}
	return (await res.text()) as T;
}
