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

export type EchoDesktopMode =
	| 'local_only'
	| 'remote_console'
	| 'user_view'
	| 'agent_view'
	| 'user_control'
	| 'agent_control';

export interface EchoDesktopModeOption {
	id: EchoDesktopMode;
	label: string;
	tooltipKey: string;
}

export const ECHO_DESKTOP_MODE_OPTIONS: readonly EchoDesktopModeOption[] = [
	{ id: 'local_only', label: 'Local Only', tooltipKey: 'echo.desktop.mode_local_only_tooltip' },
	{
		id: 'remote_console',
		label: 'Remote Console',
		tooltipKey: 'echo.desktop.mode_remote_console_tooltip'
	},
	{ id: 'user_view', label: 'User View', tooltipKey: 'echo.desktop.mode_user_view_tooltip' },
	{ id: 'agent_view', label: 'Agent View', tooltipKey: 'echo.desktop.mode_agent_view_tooltip' },
	{ id: 'user_control', label: 'User Control', tooltipKey: 'echo.desktop.mode_user_control_tooltip' },
	{ id: 'agent_control', label: 'Agent Control', tooltipKey: 'echo.desktop.mode_agent_control_tooltip' }
];

export const hasEchoDesktopViewerStream = (
	mode: EchoDesktopMode | null | undefined
): boolean => Boolean(mode && mode !== 'local_only' && mode !== 'remote_console');

export const getEchoDesktopModeLabel = (mode: EchoDesktopMode): string =>
	ECHO_DESKTOP_MODE_OPTIONS.find((item) => item.id === mode)?.label ?? 'Local Only';

const LEGACY_DESKTOP_MODE_MAP: Record<string, EchoDesktopMode> = {
	private: 'local_only',
	observe: 'agent_view',
	control: 'agent_control'
};

export const normalizeEchoDesktopMode = (raw?: string | null): EchoDesktopMode => {
	const val = String(raw || '').trim().toLowerCase();
	if (val in LEGACY_DESKTOP_MODE_MAP) {
		return LEGACY_DESKTOP_MODE_MAP[val];
	}
	if (
		val === 'local_only' ||
		val === 'remote_console' ||
		val === 'user_view' ||
		val === 'agent_view' ||
		val === 'user_control' ||
		val === 'agent_control'
	) {
		return val;
	}
	return 'local_only';
};

export const formatEchoDesktopEncoderLabel = (activeEncoder?: string | null): string => {
	const raw = String(activeEncoder ?? '').trim();
	if (!raw) return '';
	if (raw.endsWith('+dda')) {
		return `${raw.slice(0, -4)} (D3D11 zero-copy)`;
	}
	if (raw === 'libx264') {
		return 'libx264 (GDI + CPU)';
	}
	if (raw === 'jpeg') {
		return 'jpeg (GDI)';
	}
	if (raw.endsWith('+gdi')) {
		return `${raw.slice(0, -4)} (GDI + GPU)`;
	}
	return `${raw} (GDI + GPU)`;
};

const normalizeEchoDesktopDevice = (device: EchoDesktopDevice): EchoDesktopDevice => ({
	...device,
	mode: normalizeEchoDesktopMode(device.mode),
	default_mode: normalizeEchoDesktopMode(device.default_mode),
	session_locked: Boolean(device.session_locked),
	clipboard_enabled: Boolean(device.clipboard_enabled),
	agent_version: typeof device.agent_version === 'string' ? device.agent_version : ''
});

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
	agent_version?: string | null;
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
	session_locked?: boolean;
	clipboard_enabled?: boolean;
	bound_chat_id?: string | null;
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
	return (res.devices ?? []).map(normalizeEchoDesktopDevice);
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
	chatId?: string | null,
	token = getEchoToken()
): Promise<EchoDesktopDevice> => {
	const payload: Record<string, unknown> = { mode };
	if (chatId) {
		payload.chat_id = chatId;
	}
	const res = await echoRequestJson<{ device: EchoDesktopDevice }>(
		`/desktop/devices/${encodeURIComponent(deviceId)}/mode`,
		token,
		{
			method: 'PATCH',
			body: JSON.stringify(payload)
		}
	);
	return normalizeEchoDesktopDevice(res.device);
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
	return normalizeEchoDesktopDevice(res.device);
};

export const setEchoDesktopClipboard = async (
	deviceId: string,
	enabled: boolean,
	token = getEchoToken()
): Promise<EchoDesktopDevice> => {
	const res = await echoRequestJson<{ device: EchoDesktopDevice }>(
		`/desktop/devices/${encodeURIComponent(deviceId)}/clipboard`,
		token,
		{
			method: 'PATCH',
			body: JSON.stringify({ enabled })
		}
	);
	return normalizeEchoDesktopDevice(res.device);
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
