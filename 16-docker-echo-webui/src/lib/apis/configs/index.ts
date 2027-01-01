// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { WEBUI_API_BASE_URL } from '$lib/constants';
import type { Banner } from '$lib/types';
import { apiRequest } from '../http';

export async function getBanners(token = ''): Promise<Banner[]> {
	return apiRequest<Banner[]>(`${WEBUI_API_BASE_URL}/configs/banners`, {
		method: 'GET',
		token
	});
}
