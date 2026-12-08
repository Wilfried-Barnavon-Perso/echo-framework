// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
import {
	ECHO_API_BASE_URL,
	buildEchoWsUrl,
	echoFetchBlob,
	echoRequestJson,
	getEchoAcceptLanguage,
	getEchoToken
} from '$lib/apis/echo';

export type EchoDesktopMode = 'private' | 'observe' | 'control';

export interface EchoDesktopMonitor {
	id: number;
	name?: string;
	width?: number;
	height?: number;
	primary?: boolean;
	[key: string]: unknown;
}

export interface EchoDesktopDevice {
	device_id: string;
	user_id: string;
	name: string;
	os_info: string | null;
	default_mode: EchoDesktopMode;
	created_at: number;
	last_seen_at: number | null;
	revoked_at: number | null;
	paired: boolean;
	online: boolean;
	mode: EchoDesktopMode;
	monitor_id: number | null;
	monitors: EchoDesktopMonitor[];
	encoders: string[];
	active_encoder: string | null;
	audio_active: boolean;
	video_viewers: number;
	audio_listeners: number;
	connected_at?: number | null;
	last_heartbeat_at?: number | null;
}

export interface EchoDesktopPairingResult {
	device_id: string;
	user_id: string;
	name: string;
	pairing_code: string;
	expires_at: number;
	default_mode: EchoDesktopMode;
	ws_url: string;
	exchange_url: string;
	pair_uri: string;
}

export interface EchoDesktopClientInfo {
	available: boolean;
	version: string | null;
	filename: string | null;
	size_bytes: number | null;
	sha256: string | null;
	updated_at: number | string | null;
	platform: string | null;
}

export const listEchoDesktopDevices = async (
	token = getEchoToken()
): Promise<EchoDesktopDevice[]> => {
	const res = await echoRequestJson<{ devices?: EchoDesktopDevice[] }>('/desktop/devices', token, {
		method: 'GET'
	});
	return res.devices ?? [];
};

export const createEchoDesktopDevice = (
	name: string,
	token = getEchoToken()
): Promise<EchoDesktopPairingResult> =>
	echoRequestJson<EchoDesktopPairingResult>('/desktop/devices', token, {
		method: 'POST',
		body: JSON.stringify({ name })
	});

export const rePairEchoDesktopDevice = (
	deviceId: string,
	token = getEchoToken()
): Promise<EchoDesktopPairingResult> =>
	echoRequestJson<EchoDesktopPairingResult>(
		`/desktop/devices/${encodeURIComponent(deviceId)}/re-pair`,
		token,
		{
			method: 'POST'
		}
	);

export const revokeEchoDesktopDevice = (
	deviceId: string,
	token = getEchoToken()
): Promise<{ status: string; device_id: string }> =>
	echoRequestJson<{ status: string; device_id: string }>(
		`/desktop/devices/${encodeURIComponent(deviceId)}`,
		token,
		{
			method: 'DELETE'
		}
	);

export const setEchoDesktopMode = async (
	deviceId: string,
	mode: EchoDesktopMode,
	token = getEchoToken()
): Promise<EchoDesktopDevice> => {
	const res = await echoRequestJson<{ device: EchoDesktopDevice }>(
		`/desktop/devices/${encodeURIComponent(deviceId)}/mode`,
		token,
		{
			method: 'PATCH',
			body: JSON.stringify({ mode })
		}
	);
	return res.device;
};

export const selectEchoDesktopMonitor = async (
	deviceId: string,
	monitorId: number,
	token = getEchoToken()
): Promise<EchoDesktopDevice> => {
	const res = await echoRequestJson<{ device: EchoDesktopDevice }>(
		`/desktop/devices/${encodeURIComponent(deviceId)}/monitor`,
		token,
		{
			method: 'PATCH',
			body: JSON.stringify({ monitor_id: monitorId })
		}
	);
	return res.device;
};

export const getEchoDesktopClientInfo = (
	token = getEchoToken()
): Promise<EchoDesktopClientInfo> =>
	echoRequestJson<EchoDesktopClientInfo>('/desktop/client/info', token, {
		method: 'GET'
	});

export const downloadEchoDesktopInstaller = (token = getEchoToken()): Promise<Blob> =>
	echoFetchBlob('/desktop/client/download', token);

export const downloadEchoDesktopBundle = async (
	payload: { name?: string; device_id?: string | null },
	token = getEchoToken()
): Promise<Blob> => {
	const headers = new Headers({
		'Content-Type': 'application/json'
	});
	if (token) {
		headers.set('Authorization', `Bearer ${token}`);
	}
	const acceptLang = getEchoAcceptLanguage();
	if (acceptLang) {
		headers.set('Accept-Language', acceptLang);
	}
	const res = await fetch(`${ECHO_API_BASE_URL}/desktop/client/bundle`, {
		method: 'POST',
		headers,
		body: JSON.stringify(payload)
	});
	if (!res.ok) {
		let message = `HTTP ${res.status}`;
		try {
			const err = await res.json();
			if (err && typeof err === 'object') {
				message = err.detail || err.error || err.message || message;
			}
		} catch {
			// Ignore non-JSON error responses
		}
		throw new Error(message);
	}
	return res.blob();
};

export const triggerEchoBlobDownload = (blob: Blob, filename: string): void => {
	const url = URL.createObjectURL(blob);
	const anchor = document.createElement('a');
	anchor.href = url;
	anchor.download = filename;
	document.body.appendChild(anchor);
	anchor.click();
	anchor.remove();
	URL.revokeObjectURL(url);
};

export const openEchoDesktopWs = (
	deviceId: string,
	channel: 'stream' | 'audio',
	token = getEchoToken(),
	onAuthed?: (ws: WebSocket) => void
): WebSocket => {
	const ws = new WebSocket(buildEchoWsUrl(`/desktop/${encodeURIComponent(deviceId)}/${channel}`));
	ws.binaryType = 'arraybuffer';
	ws.addEventListener('open', () => {
		ws.send(JSON.stringify({ type: 'auth', token }));
		onAuthed?.(ws);
	});
	return ws;
};
