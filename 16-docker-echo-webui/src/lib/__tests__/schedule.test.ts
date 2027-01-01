// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { describe, expect, it } from 'vitest';
import {
	SCHEDULE_FREQUENCIES,
	buildRrule,
	dateFromNs,
	humanizeRrule,
	isFutureOnceDate,
	nsFromDate,
	parseRrule
} from '$lib/utils/schedule';

describe('schedule utils', () => {
	it('exposes the 8 supported frequencies', () => {
		expect(SCHEDULE_FREQUENCIES).toEqual([
			'ONCE',
			'MINUTELY',
			'HOURLY',
			'DAILY',
			'WEEKLY',
			'MONTHLY',
			'YEARLY',
			'CUSTOM'
		]);
	});

	it('round-trips ONCE, DAILY, WEEKLY, MONTHLY and YEARLY rules', () => {
		const once = buildRrule({ frequency: 'ONCE', onceDateTime: '2030-06-15T14:30' });
		expect(once).toBe('DTSTART:20300615T143000\nRRULE:FREQ=DAILY;COUNT=1');
		const parsedOnce = parseRrule(once);
		expect(parsedOnce.frequency).toBe('ONCE');
		expect(parsedOnce.onceDateTime).toBe('2030-06-15T14:30');

		const daily = buildRrule({ frequency: 'DAILY', interval: 2, hour: 8, minute: 15 });
		expect(daily).toBe('RRULE:FREQ=DAILY;INTERVAL=2;BYHOUR=8;BYMINUTE=15');
		const parsedDaily = parseRrule(daily);
		expect(parsedDaily.frequency).toBe('DAILY');
		expect(parsedDaily.interval).toBe(2);
		expect(parsedDaily.hour).toBe(8);
		expect(parsedDaily.minute).toBe(15);

		const weekly = buildRrule({
			frequency: 'WEEKLY',
			interval: 1,
			byDay: ['MO', 'WE', 'FR'],
			hour: 9,
			minute: 0
		});
		expect(weekly).toBe('RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR;BYHOUR=9;BYMINUTE=0');
		expect(parseRrule(weekly).byDay).toEqual(['MO', 'WE', 'FR']);

		const monthly = buildRrule({ frequency: 'MONTHLY', byMonthDay: 15, hour: 10, minute: 30 });
		expect(monthly).toBe('RRULE:FREQ=MONTHLY;BYMONTHDAY=15;BYHOUR=10;BYMINUTE=30');
		expect(parseRrule(monthly).byMonthDay).toBe(15);

		const yearly = buildRrule({ frequency: 'YEARLY', byMonth: 12, byMonthDay: 25, hour: 7, minute: 0 });
		expect(yearly).toBe('RRULE:FREQ=YEARLY;BYMONTH=12;BYMONTHDAY=25;BYHOUR=7;BYMINUTE=0');
		expect(parseRrule(yearly).byMonth).toBe(12);
	});

	it('falls back to CUSTOM for unsupported rules and humanizes cleanly', () => {
		const raw = 'RRULE:FREQ=DAILY;BYSECOND=30';
		expect(parseRrule(raw).frequency).toBe('CUSTOM');
		expect(humanizeRrule(raw)).toBe(raw);
		expect(humanizeRrule('RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0')).toBe('Daily at 09:00');
		expect(humanizeRrule('RRULE:FREQ=MINUTELY;INTERVAL=15')).toBe('Every 15 min');
	});

	it('validates ONCE future dates', () => {
		const now = new Date('2027-01-01T12:00:00Z');
		expect(isFutureOnceDate('2027-01-01T12:01:00Z', now)).toBe(true);
		expect(isFutureOnceDate('2027-01-01T11:59:00Z', now)).toBe(false);
		expect(isFutureOnceDate('not-a-date', now)).toBe(false);
	});

	it('converts Date <-> epoch nanoseconds without millisecond drift', () => {
		const sample = new Date('2027-05-20T08:45:12.345Z');
		const ns = nsFromDate(sample);
		expect(ns).toBe(sample.getTime() * 1_000_000);
		expect(dateFromNs(ns).getTime()).toBe(sample.getTime());
	});
});
