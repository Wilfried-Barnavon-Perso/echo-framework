// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import dayjs from 'dayjs';
import relativeTime from 'dayjs/plugin/relativeTime';
import localizedFormat from 'dayjs/plugin/localizedFormat';
import 'dayjs/locale/en';
import 'dayjs/locale/fr';
import 'dayjs/locale/es';
import 'dayjs/locale/de';
import 'dayjs/locale/it';
import 'dayjs/locale/pt';

dayjs.extend(relativeTime);
dayjs.extend(localizedFormat);

const SUPPORTED_DAYJS_LOCALES = new Set(['en', 'fr', 'es', 'de', 'it', 'pt']);

/**
 * Normalizes a BCP-47 locale tag to one of the 6 sovereign ECHO dayjs locales.
 * @param {string | null | undefined} lang
 * @returns {string}
 */
export function getDayjsLocale(lang) {
	if (!lang || typeof lang !== 'string') return 'en';
	const base = lang.trim().toLowerCase().split(/[-_]/)[0];
	return SUPPORTED_DAYJS_LOCALES.has(base) ? base : 'en';
}

export default dayjs;
