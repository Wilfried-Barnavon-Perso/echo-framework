// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { afterEach, describe, expect, it, vi } from 'vitest';
import { uploadFileWithProgress } from '$lib/apis/files/upload';

class MockXHR {
	static lastInstance: MockXHR | null = null;
	method = '';
	url = '';
	withCredentials = false;
	headers: Record<string, string> = {};
	body: FormData | null = null;
	status = 200;
	responseText = '';
	aborted = false;
	upload: { onprogress: ((ev: ProgressEvent) => void) | null } = { onprogress: null };
	onload: (() => void) | null = null;
	onerror: (() => void) | null = null;
	onabort: (() => void) | null = null;
	onSend: ((xhr: MockXHR) => void) | null = null;

	constructor() {
		MockXHR.lastInstance = this;
	}

	open(method: string, url: string) {
		this.method = method;
		this.url = url;
	}

	setRequestHeader(key: string, value: string) {
		this.headers[key] = value;
	}

	send(body: FormData) {
		this.body = body;
		queueMicrotask(() => {
			if (this.aborted) return;
			this.onSend?.(this);
		});
	}

	abort() {
		this.aborted = true;
		this.onabort?.();
	}
}

describe('uploadFileWithProgress', () => {
	afterEach(() => {
		vi.unstubAllGlobals();
		MockXHR.lastInstance = null;
	});

	it('streams upload progress and injects chat_id in metadata', async () => {
		const progressValues: number[] = [];
		class AutoOkXHR extends MockXHR {
			override onSend = (xhr: MockXHR) => {
				xhr.upload.onprogress?.({
					lengthComputable: true,
					loaded: 50,
					total: 100
				} as ProgressEvent);
				xhr.status = 200;
				xhr.responseText = JSON.stringify({
					id: 'file-1',
					filename: 'big.bin',
					data: { status: 'completed' }
				});
				xhr.onload?.();
			};
		}
		vi.stubGlobal('XMLHttpRequest', AutoOkXHR);

		const file = new File(['hello'], 'big.bin', { type: 'application/octet-stream' });
		const res = await uploadFileWithProgress('tok-123', file, {
			chatId: 'chat-42',
			metadata: { custom: true },
			onProgress: (pct) => progressValues.push(pct)
		});

		const xhr = MockXHR.lastInstance!;
		expect(xhr.method).toBe('POST');
		expect(xhr.url).toContain('/api/v1/files/?process=true');
		expect(xhr.headers.Authorization).toBe('Bearer tok-123');
		expect(JSON.parse(String(xhr.body?.get('metadata')))).toEqual({
			custom: true,
			chat_id: 'chat-42'
		});
		expect(progressValues).toEqual([50, 100]);
		expect(res.id).toBe('file-1');
	});

	it('aborts in-flight XHR when AbortSignal fires', async () => {
		vi.stubGlobal('XMLHttpRequest', MockXHR);
		const controller = new AbortController();
		const file = new File(['data'], 'cancel.txt', { type: 'text/plain' });

		const promise = uploadFileWithProgress('tok', file, { signal: controller.signal });
		controller.abort();

		await expect(promise).rejects.toMatchObject({ name: 'AbortError' });
		expect(MockXHR.lastInstance?.aborted).toBe(true);
	});
});
