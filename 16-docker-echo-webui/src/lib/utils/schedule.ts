// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const SCHEDULE_FREQUENCIES = [
	'ONCE',
	'MINUTELY',
	'HOURLY',
	'DAILY',
	'WEEKLY',
	'MONTHLY',
	'YEARLY',
	'CUSTOM'
] as const;

export type ScheduleFrequency = (typeof SCHEDULE_FREQUENCIES)[number];
export const WEEKDAYS = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'] as const;

export interface ScheduleConfig {
	frequency: ScheduleFrequency;
	interval: number;
	hour: number;
	minute: number;
	byDay: string[];
	byMonthDay: number;
	byMonth: number;
	onceDateTime: string;
	rawRule: string;
}

const NS_PER_MS = 1_000_000;
const KNOWN_KEYS = new Set(['FREQ', 'INTERVAL', 'BYHOUR', 'BYMINUTE', 'BYDAY', 'BYMONTHDAY', 'BYMONTH', 'COUNT']);
const pad2 = (n: number): string => String(Math.max(0, Math.floor(n))).padStart(2, '0');
const clamp = (v: unknown, min: number, max: number, fallback: number): number => {
	const n = Math.floor(Number(v));
	return Number.isFinite(n) ? Math.min(max, Math.max(min, n)) : fallback;
};

const toMs = (value: Date | number | string): number =>
	value instanceof Date ? value.getTime() : typeof value === 'number' ? value : Date.parse(value);

export function nsFromDate(value: Date | number | string): number {
	const ms = toMs(value);
	if (!Number.isFinite(ms)) throw new Error('Invalid date value');
	return Math.trunc(ms) * NS_PER_MS;
}

export const dateFromNs = (ns: number): Date => new Date(Math.trunc(ns / NS_PER_MS));

export function isFutureOnceDate(value: Date | number | string, now: Date = new Date()): boolean {
	const ms = toMs(value);
	return Number.isFinite(ms) && ms > now.getTime();
}

const formatDtStart = (d: Date): string =>
	`${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}T${pad2(d.getHours())}${pad2(d.getMinutes())}00`;

const formatLocalDateTimeInput = (d: Date): string =>
	`${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`;

export function defaultScheduleConfig(): ScheduleConfig {
	const future = new Date(Date.now() + 3_600_000);
	future.setSeconds(0, 0);
	return {
		frequency: 'DAILY',
		interval: 1,
		hour: 9,
		minute: 0,
		byDay: ['MO'],
		byMonthDay: 1,
		byMonth: 1,
		onceDateTime: formatLocalDateTimeInput(future),
		rawRule: 'RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0'
	};
}

export function buildRrule(config: Partial<ScheduleConfig>): string {
	const freq = config.frequency ?? 'DAILY';
	const interval = Math.max(1, clamp(config.interval, 1, 10_000, 1));
	const hour = clamp(config.hour, 0, 23, 0);
	const minute = clamp(config.minute, 0, 59, 0);

	if (freq === 'CUSTOM') return (config.rawRule ?? '').trim();
	if (freq === 'ONCE') {
		const dt = config.onceDateTime ? new Date(config.onceDateTime) : new Date(Date.now() + 3_600_000);
		return Number.isNaN(dt.getTime()) ? '' : `DTSTART:${formatDtStart(dt)}\nRRULE:FREQ=DAILY;COUNT=1`;
	}
	if (freq === 'MINUTELY') return `RRULE:FREQ=MINUTELY;INTERVAL=${interval}`;
	if (freq === 'HOURLY') return `RRULE:FREQ=HOURLY;INTERVAL=${interval};BYMINUTE=${minute}`;

	const parts = [`FREQ=${freq}`];
	if (interval > 1) parts.push(`INTERVAL=${interval}`);
	if (freq === 'WEEKLY') {
		const days = (config.byDay ?? []).filter((d) => WEEKDAYS.includes(d as (typeof WEEKDAYS)[number]));
		if (days.length > 0) parts.push(`BYDAY=${days.join(',')}`);
	} else if (freq === 'MONTHLY') {
		parts.push(`BYMONTHDAY=${clamp(config.byMonthDay, 1, 31, 1)}`);
	} else if (freq === 'YEARLY') {
		parts.push(`BYMONTH=${clamp(config.byMonth, 1, 12, 1)}`, `BYMONTHDAY=${clamp(config.byMonthDay, 1, 31, 1)}`);
	}
	parts.push(`BYHOUR=${hour}`, `BYMINUTE=${minute}`);
	return `RRULE:${parts.join(';')}`;
}

export function parseRrule(rrule: string): ScheduleConfig {
	const cfg = defaultScheduleConfig();
	const trimmed = (rrule ?? '').trim();
	if (!trimmed) return cfg;
	cfg.rawRule = trimmed;

	let dtStart: Date | null = null;
	let ruleLine = '';
	for (const line of trimmed.split(/\r?\n/).map((l) => l.trim()).filter(Boolean)) {
		const upper = line.toUpperCase();
		if (upper.startsWith('DTSTART:')) {
			const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})?$/.exec(line.slice(8).replace(/Z$/i, ''));
			if (m) dtStart = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] ?? 0));
		} else if (upper.startsWith('RRULE:')) {
			ruleLine = line.slice(6);
		} else if (upper.startsWith('FREQ=')) {
			ruleLine = line;
		}
	}
	if (!ruleLine) {
		cfg.frequency = 'CUSTOM';
		return cfg;
	}

	const kv: Record<string, string> = {};
	for (const seg of ruleLine.split(';')) {
		const eq = seg.indexOf('=');
		if (eq > 0) kv[seg.slice(0, eq).trim().toUpperCase()] = seg.slice(eq + 1).trim();
	}
	if (Object.keys(kv).some((k) => !KNOWN_KEYS.has(k))) {
		cfg.frequency = 'CUSTOM';
		return cfg;
	}
	if (kv.COUNT === '1' && dtStart) {
		cfg.frequency = 'ONCE';
		cfg.onceDateTime = formatLocalDateTimeInput(dtStart);
		cfg.hour = dtStart.getHours();
		cfg.minute = dtStart.getMinutes();
		return cfg;
	}
	const freq = (kv.FREQ ?? '').toUpperCase() as ScheduleFrequency;
	if (kv.COUNT || !SCHEDULE_FREQUENCIES.includes(freq) || freq === 'ONCE' || freq === 'CUSTOM') {
		cfg.frequency = 'CUSTOM';
		return cfg;
	}

	cfg.frequency = freq;
	cfg.interval = kv.INTERVAL ? clamp(kv.INTERVAL, 1, 10_000, 1) : 1;
	cfg.hour = kv.BYHOUR !== undefined ? clamp(kv.BYHOUR, 0, 23, cfg.hour) : cfg.hour;
	cfg.minute = kv.BYMINUTE !== undefined ? clamp(kv.BYMINUTE, 0, 59, cfg.minute) : cfg.minute;
	if (kv.BYDAY) cfg.byDay = kv.BYDAY.split(',').map((d) => d.trim().toUpperCase()).filter(Boolean);
	if (kv.BYMONTHDAY) cfg.byMonthDay = clamp(kv.BYMONTHDAY, 1, 31, 1);
	if (kv.BYMONTH) cfg.byMonth = clamp(kv.BYMONTH, 1, 12, 1);
	return cfg;
}

export function humanizeRrule(rrule: string): string {
	const cfg = parseRrule(rrule);
	const t = `${pad2(cfg.hour)}:${pad2(cfg.minute)}`;
	switch (cfg.frequency) {
		case 'ONCE':
			return `Once (${cfg.onceDateTime.replace('T', ' ')})`;
		case 'MINUTELY':
			return cfg.interval === 1 ? 'Every minute' : `Every ${cfg.interval} min`;
		case 'HOURLY':
			return cfg.interval === 1 ? `Hourly at :${pad2(cfg.minute)}` : `Every ${cfg.interval}h at :${pad2(cfg.minute)}`;
		case 'DAILY':
			return cfg.interval === 1 ? `Daily at ${t}` : `Every ${cfg.interval} days at ${t}`;
		case 'WEEKLY': {
			const days = cfg.byDay.length > 0 ? cfg.byDay.join(', ') : 'MO';
			return cfg.interval === 1 ? `Weekly (${days}) at ${t}` : `Every ${cfg.interval} weeks (${days}) at ${t}`;
		}
		case 'MONTHLY':
			return cfg.interval === 1
				? `Monthly (day ${cfg.byMonthDay}) at ${t}`
				: `Every ${cfg.interval} months (day ${cfg.byMonthDay}) at ${t}`;
		case 'YEARLY':
			return `Yearly (${pad2(cfg.byMonth)}-${pad2(cfg.byMonthDay)}) at ${t}`;
		case 'CUSTOM':
			return cfg.rawRule || 'Custom schedule';
	}
}
