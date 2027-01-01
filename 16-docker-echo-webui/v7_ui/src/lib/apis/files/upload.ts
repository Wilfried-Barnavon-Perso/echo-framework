// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { ApiError, buildAuthHeaders } from '../http';

const FILES_BASE = `${WEBUI_API_BASE_URL}/files`;

export interface UploadProgressOptions {
	process?: boolean;
	chatId?: string;
	metadata?: Record<string, unknown>;
	onProgress?: (pct: number) => void;
	onStatus?: (status: string, error?: string) => void;
	signal?: AbortSignal;
}

export interface UploadedFileResponse {
	id: string;
	filename: string;
	data?: { status?: string; content?: string; error?: string; [key: string]: unknown };
	meta?: Record<string, unknown>;
	[key: string]: unknown;
}

function parseXhrError(xhr: XMLHttpRequest): ApiError {
	let detail: unknown = xhr.responseText;
	let message = `HTTP ${xhr.status}`;
	try {
		const parsed = JSON.parse(xhr.responseText);
		detail = parsed;
		message = String(parsed?.detail ?? parsed?.error ?? parsed?.message ?? message);
	} catch {
		if (xhr.responseText.trim()) message = xhr.responseText.trim();
	}
	return new ApiError(message, xhr.status, detail);
}

async function followFileProcessSse(
	token: string,
	fileId: string,
	onStatus?: (status: string, error?: string) => void,
	signal?: AbortSignal
): Promise<{ status: string; error?: string }> {
	const url = `${FILES_BASE}/${encodeURIComponent(fileId)}/process/status?stream=true`;
	const res = await fetch(url, {
		method: 'GET',
		credentials: 'include',
		signal,
		headers: buildAuthHeaders(token, { Accept: 'text/event-stream' })
	});
	if (!res.ok || !res.body) throw new ApiError(`HTTP ${res.status}`, res.status);
	const reader = res.body.getReader();
	const decoder = new TextDecoder();
	let buffer = '';
	let lastStatus = 'processing';
	let lastError: string | undefined;
	while (true) {
		const { value, done } = await reader.read();
		if (done) break;
		buffer += decoder.decode(value, { stream: true });
		const blocks = buffer.split('\n\n');
		buffer = blocks.pop() ?? '';
		for (const block of blocks) {
			for (const line of block.split('\n')) {
				if (!line.startsWith('data:')) continue;
				const raw = line.slice(5).trim();
				if (!raw) continue;
				try {
					const payload = JSON.parse(raw) as { status?: string; error?: string };
					if (!payload.status) continue;
					lastStatus = payload.status;
					lastError = payload.error;
					onStatus?.(lastStatus, lastError);
					if (lastStatus === 'completed' || lastStatus === 'failed' || lastStatus === 'not_found') {
						return { status: lastStatus, error: lastError };
					}
				} catch {
					// Ignore malformed SSE chunks.
				}
			}
		}
	}
	return { status: lastStatus, error: lastError };
}

export async function uploadFileWithProgress(
	token: string,
	file: File,
	options: UploadProgressOptions = {}
): Promise<UploadedFileResponse> {
	const { process = true, chatId, metadata, onProgress, onStatus, signal } = options;
	const formData = new FormData();
	formData.append('file', file);
	const mergedMetadata: Record<string, unknown> = { ...(metadata ?? {}) };
	if (chatId && mergedMetadata.chat_id === undefined) mergedMetadata.chat_id = chatId;
	if (Object.keys(mergedMetadata).length > 0) {
		formData.append('metadata', JSON.stringify(mergedMetadata));
	}
	const url = `${FILES_BASE}/?process=${String(process)}`;
	const uploaded = await new Promise<UploadedFileResponse>((resolve, reject) => {
		if (signal?.aborted) return reject(new DOMException('Upload aborted', 'AbortError'));
		const xhr = new XMLHttpRequest();
		const onAbort = () => xhr.abort();
		const cleanup = () => signal?.removeEventListener('abort', onAbort);
		xhr.open('POST', url, true);
		xhr.withCredentials = true;
		xhr.setRequestHeader('Accept', 'application/json');
		if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`);
		if (xhr.upload && onProgress) {
			xhr.upload.onprogress = (ev: ProgressEvent) => {
				if (ev.lengthComputable && ev.total > 0) {
					onProgress(Math.min(100, Math.round((ev.loaded / ev.total) * 100)));
				}
			};
		}
		xhr.onload = () => {
			cleanup();
			if (xhr.status < 200 || xhr.status >= 300) return reject(parseXhrError(xhr));
			onProgress?.(100);
			try {
				resolve(JSON.parse(xhr.responseText) as UploadedFileResponse);
			} catch {
				reject(new ApiError('Invalid JSON response', xhr.status, xhr.responseText));
			}
		};
		xhr.onerror = () => { cleanup(); reject(new ApiError('Network error during upload', 0)); };
		xhr.onabort = () => { cleanup(); reject(new DOMException('Upload aborted', 'AbortError')); };
		signal?.addEventListener('abort', onAbort, { once: true });
		xhr.send(formData);
	});
	if (process && uploaded?.id && uploaded.data?.status && uploaded.data.status !== 'completed') {
		const finalState = await followFileProcessSse(token, uploaded.id, onStatus, signal);
		uploaded.data = { ...(uploaded.data ?? {}), ...finalState };
	}
	return uploaded;
}
