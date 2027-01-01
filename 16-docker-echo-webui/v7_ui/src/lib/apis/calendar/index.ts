// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import { apiRequest } from '../http';

const CALENDARS_BASE = `${WEBUI_API_BASE_URL}/calendars`;

export const SCHEDULED_TASKS_CALENDAR_ID = '__scheduled_tasks__';

export type RsvpStatus = 'accepted' | 'declined' | 'tentative' | 'pending';

export interface CalendarModel {
	id: string;
	user_id: string;
	name: string;
	color?: string | null;
	is_default: boolean;
	is_system?: boolean;
	data?: Record<string, unknown> | null;
	meta?: Record<string, unknown> | null;
	access_grants?: Array<Record<string, unknown>>;
	created_at: number;
	updated_at: number;
}

export interface CalendarEventAttendeeModel {
	id?: string;
	event_id?: string;
	user_id: string;
	status: RsvpStatus | string;
	meta?: Record<string, unknown> | null;
	created_at?: number;
	updated_at?: number;
}

export interface CalendarEventModel {
	id: string;
	calendar_id: string;
	user_id: string;
	title: string;
	description?: string | null;
	start_at: number;
	end_at?: number | null;
	all_day: boolean;
	rrule?: string | null;
	color?: string | null;
	location?: string | null;
	data?: Record<string, unknown> | null;
	meta?: {
		alert_minutes?: number | null;
		automation_id?: string;
		run_id?: string;
		chat_id?: string | null;
		status?: string;
		[key: string]: unknown;
	} | null;
	is_cancelled: boolean;
	attendees: CalendarEventAttendeeModel[];
	created_at: number;
	updated_at: number;
	user?: { id: string; name?: string; email?: string } | null;
}

export interface CalendarForm {
	name: string;
	color?: string | null;
	data?: Record<string, unknown> | null;
	meta?: Record<string, unknown> | null;
	access_grants?: Array<Record<string, unknown>> | null;
}

export interface CalendarUpdateForm {
	name?: string | null;
	color?: string | null;
	data?: Record<string, unknown> | null;
	meta?: Record<string, unknown> | null;
}

export interface CalendarEventForm {
	calendar_id: string;
	title: string;
	description?: string | null;
	start_at: number;
	end_at?: number | null;
	all_day?: boolean;
	rrule?: string | null;
	color?: string | null;
	location?: string | null;
	data?: Record<string, unknown> | null;
	meta?: Record<string, unknown> | null;
	attendees?: Array<{ user_id: string; status?: RsvpStatus | string }> | null;
}

export interface CalendarEventUpdateForm extends Partial<CalendarEventForm> {
	is_cancelled?: boolean | null;
}

export interface CalendarEventListResponse {
	items: CalendarEventModel[];
	total: number;
}

export const getCalendars = (token = ''): Promise<CalendarModel[]> =>
	apiRequest<CalendarModel[]>(`${CALENDARS_BASE}/`, { method: 'GET', token });

export const createCalendar = (token: string, form: CalendarForm): Promise<CalendarModel> =>
	apiRequest<CalendarModel>(`${CALENDARS_BASE}/create`, { method: 'POST', token, json: form });

export const updateCalendar = (
	token: string,
	calendarId: string,
	form: CalendarUpdateForm
): Promise<CalendarModel> =>
	apiRequest<CalendarModel>(`${CALENDARS_BASE}/${encodeURIComponent(calendarId)}/update`, {
		method: 'POST', token, json: form
	});

export const deleteCalendar = (token: string, calendarId: string): Promise<{ status: boolean }> =>
	apiRequest<{ status: boolean }>(`${CALENDARS_BASE}/${encodeURIComponent(calendarId)}/delete`, {
		method: 'DELETE', token
	});

export function getCalendarEvents(
	token: string,
	start: string,
	end: string,
	calendarIds?: string[]
): Promise<CalendarEventModel[]> {
	const qs = new URLSearchParams({ start, end });
	if (calendarIds && calendarIds.length > 0) qs.set('calendar_ids', calendarIds.join(','));
	return apiRequest<CalendarEventModel[]>(`${CALENDARS_BASE}/events?${qs.toString()}`, { method: 'GET', token });
}

export const getCalendarEventById = (token: string, eventId: string): Promise<CalendarEventModel> =>
	apiRequest<CalendarEventModel>(`${CALENDARS_BASE}/events/${encodeURIComponent(eventId)}`, { method: 'GET', token });

export const createCalendarEvent = (token: string, form: CalendarEventForm): Promise<CalendarEventModel> =>
	apiRequest<CalendarEventModel>(`${CALENDARS_BASE}/events/create`, { method: 'POST', token, json: form });

export const updateCalendarEvent = (
	token: string,
	eventId: string,
	form: CalendarEventUpdateForm
): Promise<CalendarEventModel> =>
	apiRequest<CalendarEventModel>(`${CALENDARS_BASE}/events/${encodeURIComponent(eventId)}/update`, {
		method: 'POST', token, json: form
	});

export const deleteCalendarEvent = (token: string, eventId: string): Promise<{ status: boolean }> =>
	apiRequest<{ status: boolean }>(`${CALENDARS_BASE}/events/${encodeURIComponent(eventId)}/delete`, {
		method: 'DELETE', token
	});

export function searchCalendarEvents(
	token: string,
	query = '',
	skip = 0,
	limit = 30
): Promise<CalendarEventListResponse> {
	const qs = new URLSearchParams({ skip: String(skip), limit: String(limit) });
	if (query) qs.set('query', query);
	return apiRequest<CalendarEventListResponse>(`${CALENDARS_BASE}/events/search?${qs.toString()}`, {
		method: 'GET', token
	});
}

export const rsvpCalendarEvent = (
	token: string,
	eventId: string,
	status: RsvpStatus
): Promise<{ status: boolean; rsvp: RsvpStatus }> =>
	apiRequest<{ status: boolean; rsvp: RsvpStatus }>(
		`${CALENDARS_BASE}/events/${encodeURIComponent(eventId)}/rsvp`,
		{ method: 'POST', token, json: { status } }
	);
