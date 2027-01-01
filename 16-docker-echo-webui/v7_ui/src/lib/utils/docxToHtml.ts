// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import DOMPurify from 'dompurify';

export interface DocxConversionResult {
	html: string;
	messages: string[];
}

export async function docxArrayBufferToHtml(arrayBuffer: ArrayBuffer): Promise<DocxConversionResult> {
	const mammoth = await import('mammoth');
	const convert = mammoth.convertToHtml ?? mammoth.default?.convertToHtml;
	if (typeof convert !== 'function') {
		throw new Error('mammoth convertToHtml unavailable');
	}
	const result = await convert({ arrayBuffer });
	const rawHtml = typeof result?.value === 'string' ? result.value : '';
	const html =
		typeof window !== 'undefined'
			? DOMPurify.sanitize(rawHtml, {
					ALLOWED_URI_REGEXP: /^(?:(?:https?|mailto|tel):|data:image\/(?:png|jpeg|jpg|gif|webp);base64,)/i
				})
			: rawHtml;
	const messages = Array.isArray(result?.messages)
		? result.messages.map((m: { message?: string }) => String(m?.message ?? '')).filter(Boolean)
		: [];
	return { html, messages };
}
