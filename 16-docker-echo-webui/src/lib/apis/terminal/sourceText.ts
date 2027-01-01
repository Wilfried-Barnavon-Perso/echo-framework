// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const MAX_SOURCE_TEXT_BYTES = 2 * 1024 * 1024;

const BINARY_CONTENT_TYPE_RE =
	/^(image\/(?!svg\+xml)|audio\/|video\/)|application\/(pdf|zip|x-gzip|gzip|vnd\.|msword)/i;
const CONTROL_CHAR_RE = /[\x00-\x08\x0e-\x1f\x7f]/;

export function normalizeSourceText(text: string): string {
	const withoutBom = text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
	return withoutBom.replace(/\r\n?/g, '\n');
}

function assertSourceSize(size?: number): void {
	if (size !== undefined && size > MAX_SOURCE_TEXT_BYTES) {
		throw new Error('File exceeds the 2 MiB source text limit.');
	}
}

export async function readSourceText(response: Response, signal?: AbortSignal): Promise<string> {
	signal?.throwIfAborted();
	if (!response.ok) {
		const message =
			response.status === 404
				? 'File not found.'
				: response.status === 401 || response.status === 403
					? 'Permission denied.'
					: 'Could not read file.';
		await response.body?.cancel();
		throw new Error(message);
	}
	const contentType = response.headers.get('content-type') ?? '';
	if (BINARY_CONTENT_TYPE_RE.test(contentType)) {
		await response.body?.cancel();
		throw new Error('This file is not supported as UTF-8 text.');
	}
	const reader = response.body?.getReader();
	if (!reader) {
		throw new Error('Could not read file.');
	}
	const cancel = () => void reader.cancel().catch(() => {});
	signal?.addEventListener('abort', cancel, { once: true });
	try {
		assertSourceSize(Number(response.headers.get('content-length') ?? 0));
		const decoder = new TextDecoder('utf-8', { fatal: true });
		let size = 0;
		let text = '';
		while (true) {
			signal?.throwIfAborted();
			const { done, value } = await reader.read();
			signal?.throwIfAborted();
			if (done) break;
			size += value.byteLength;
			assertSourceSize(size);
			try {
				text += decoder.decode(value, { stream: true });
			} catch {
				throw new Error('Only UTF-8 text files are supported.');
			}
		}
		try {
			text += decoder.decode();
		} catch {
			throw new Error('Only UTF-8 text files are supported.');
		}
		const normalized = normalizeSourceText(text);
		if (CONTROL_CHAR_RE.test(normalized)) {
			throw new Error('This file is not supported as UTF-8 text.');
		}
		return normalized;
	} finally {
		signal?.removeEventListener('abort', cancel);
		await reader.cancel().catch(() => {});
		reader.releaseLock();
	}
}
