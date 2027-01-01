// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { ECHO_API_BASE_URL, WEBUI_API_BASE_URL } from '$lib/constants';
import { ApiError, apiRequest, buildAuthHeaders } from './http';

const EMBED_ID_RE = /^[a-f0-9]{16,64}$/;
const EMBED_ASSET_RE = /^[a-f0-9]{16,64}\.[a-z0-9]{2,5}$/;

export interface EchoOfficePreviewResponse {
	markdown: string;
	truncated?: boolean;
	empty?: boolean;
	[key: string]: unknown;
}

export interface FileDataContentResponse {
	content?: string;
	[key: string]: unknown;
}

export interface FileRecordResponse {
	id: string;
	filename: string;
	hash?: string | null;
	meta?: { name?: string; content_type?: string; size?: number; [key: string]: unknown };
	data?: { content?: string; [key: string]: unknown };
	created_at?: number;
	updated_at?: number;
	[key: string]: unknown;
}

export const isValidEmbedId = (embedId: string): boolean => EMBED_ID_RE.test(embedId);
export const isValidEmbedAsset = (asset: string): boolean => EMBED_ASSET_RE.test(asset);

export async function fetchEchoEmbedHtml(
	token: string,
	chatId: string,
	embedId: string
): Promise<string> {
	if (!chatId || !EMBED_ID_RE.test(embedId)) {
		throw new ApiError('Invalid embed identifier', 400);
	}
	return apiRequest<string>(
		`${ECHO_API_BASE_URL}/embeds/${encodeURIComponent(chatId)}/${encodeURIComponent(embedId)}`,
		{
			method: 'GET',
			token,
			headers: { Accept: 'text/html, text/plain;q=0.9, */*;q=0.8' }
		}
	);
}

export async function fetchEchoEmbedAsset(
	token: string,
	chatId: string,
	asset: string
): Promise<Blob> {
	if (!chatId || !EMBED_ASSET_RE.test(asset)) {
		throw new ApiError('Invalid embed asset identifier', 400);
	}
	const url = `${ECHO_API_BASE_URL}/embeds/${encodeURIComponent(chatId)}/assets/${encodeURIComponent(asset)}`;
	const res = await fetch(url, {
		method: 'GET',
		credentials: 'include',
		headers: buildAuthHeaders(token, { Accept: '*/*' }, false)
	});
	if (!res.ok) throw new ApiError(`HTTP ${res.status}`, res.status);
	return res.blob();
}

export async function invokeMcpAppRpc<T = unknown>(
	token: string,
	serverId: string,
	payload: unknown
): Promise<T> {
	if (!serverId) throw new ApiError('Missing MCP server identifier', 400);
	return apiRequest<T>(
		`${WEBUI_API_BASE_URL}/tools/id/${encodeURIComponent(serverId)}/mcp/app/rpc`,
		{ method: 'POST', token, json: payload }
	);
}

export const getFileOfficePreview = (
	token: string,
	fileId: string,
	signal?: AbortSignal
): Promise<EchoOfficePreviewResponse> =>
	apiRequest<EchoOfficePreviewResponse>(
		`${WEBUI_API_BASE_URL}/files/${encodeURIComponent(fileId)}/office-preview`,
		{ method: 'GET', token, signal }
	);

export const getFileDataContent = (
	token: string,
	fileId: string,
	signal?: AbortSignal
): Promise<FileDataContentResponse> =>
	apiRequest<FileDataContentResponse>(
		`${WEBUI_API_BASE_URL}/files/${encodeURIComponent(fileId)}/data/content`,
		{ method: 'GET', token, signal }
	);

export const getFileById = (
	token: string,
	fileId: string,
	signal?: AbortSignal
): Promise<FileRecordResponse> =>
	apiRequest<FileRecordResponse>(`${WEBUI_API_BASE_URL}/files/${encodeURIComponent(fileId)}`, {
		method: 'GET',
		token,
		signal
	});
