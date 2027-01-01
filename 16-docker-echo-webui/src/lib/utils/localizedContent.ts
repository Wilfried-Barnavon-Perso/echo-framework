// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

type LocaleEntry = Record<string, string>;
type LocalizedMap = Record<string, LocaleEntry>;

const isPresent = (value: unknown): value is string =>
	typeof value === 'string' && value.trim() !== '';

export const getLocaleCandidates = (locale?: string | null): string[] => {
	if (!locale) return [];
	const normalized = locale.trim();
	if (!normalized) return [];
	const base = normalized.split('-')[0];
	return base && base !== normalized ? [normalized, base] : [normalized];
};

export const resolveLocalizedString = (
	fallback: string | null | undefined,
	i18nMap: LocalizedMap | null | undefined,
	locale: string | null | undefined,
	key: string
): string => {
	for (const candidate of getLocaleCandidates(locale)) {
		const value = i18nMap?.[candidate]?.[key];
		if (isPresent(value)) return value;
	}
	return fallback ?? '';
};

export const resolveLocalizedResource = (
	resource: Record<string, unknown> | null | undefined,
	locale: string,
	field = 'name'
): string => {
	const meta = (resource?.meta ?? {}) as Record<string, unknown>;
	const actionId = typeof resource?.action_id === 'string' ? resource.action_id : '';
	const key = actionId ? `actions.${actionId}.${field}` : field;
	const fallback =
		(resource?.[field] as string | undefined) ??
		(meta[field] as string | undefined) ??
		(field === 'name' ? (resource?.id as string | undefined) : '');
	return resolveLocalizedString(
		fallback,
		meta.i18n as LocalizedMap | undefined,
		locale,
		key
	);
};
