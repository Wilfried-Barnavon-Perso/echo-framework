// Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.56.1.1

export const SUPPORTED_CURRENCIES = ['USD', 'EUR', 'GBP', 'JPY', 'CNY'] as const;

export type EchoCurrency = (typeof SUPPORTED_CURRENCIES)[number];

export interface EchoCurrencyRatesLike {
	default_currency?: string | null;
	fx_rates?: Record<string, number> | null;
}

export const CURRENCY_SYMBOLS: Record<EchoCurrency, string> = {
	USD: '$',
	EUR: '€',
	GBP: '£',
	JPY: '¥',
	CNY: '¥'
};

const SUPPORTED_CURRENCY_SET = new Set<string>(SUPPORTED_CURRENCIES);

const isPositiveFiniteRate = (value: unknown): value is number =>
	typeof value === 'number' && Number.isFinite(value) && value > 0;

export const isEchoCurrency = (value: unknown): value is EchoCurrency => {
	if (typeof value !== 'string') return false;
	return SUPPORTED_CURRENCY_SET.has(value.trim().toUpperCase());
};

export const normalizeEchoCurrency = (value?: string | null): EchoCurrency | null => {
	if (typeof value !== 'string') return null;
	const upper = value.trim().toUpperCase();
	return SUPPORTED_CURRENCY_SET.has(upper) ? (upper as EchoCurrency) : null;
};

export const resolveEffectiveCurrency = (
	userCurrency?: string | null,
	serverDefault?: string | null,
	fxRates?: Record<string, number> | null
): EchoCurrency => {
	const resolved =
		normalizeEchoCurrency(userCurrency) ?? normalizeEchoCurrency(serverDefault) ?? 'USD';
	if (resolved !== 'USD' && fxRates != null && !isPositiveFiniteRate(fxRates[resolved])) {
		return 'USD';
	}
	return resolved;
};

export const convertUsdAmount = (
	amountUsd: number,
	currency: EchoCurrency,
	fxRates?: Record<string, number> | null
): { amount: number; currency: EchoCurrency } => {
	const safeAmount = typeof amountUsd === 'number' && Number.isFinite(amountUsd) ? amountUsd : 0;
	if (currency === 'USD') {
		return { amount: safeAmount, currency: 'USD' };
	}
	const rate = fxRates?.[currency];
	if (isPositiveFiniteRate(rate)) {
		return { amount: safeAmount * rate, currency };
	}
	return { amount: safeAmount, currency: 'USD' };
};

export const formatEchoCost = (
	amount: number,
	currency: EchoCurrency | string = 'USD',
	locale?: string
): string => {
	const safeAmount = typeof amount === 'number' && Number.isFinite(amount) ? amount : 0;
	const safeCur = normalizeEchoCurrency(currency) ?? 'USD';
	const decimals = safeCur === 'JPY' || safeCur === 'CNY' ? 2 : 4;
	try {
		return new Intl.NumberFormat(locale || undefined, {
			style: 'currency',
			currency: safeCur,
			minimumFractionDigits: decimals,
			maximumFractionDigits: decimals
		}).format(safeAmount);
	} catch {
		return `${safeAmount.toFixed(decimals)} ${safeCur}`;
	}
};

export const formatUsdAsCurrency = (
	amountUsd: number,
	userCurrency?: string | null,
	rates?: EchoCurrencyRatesLike | null,
	locale?: string
): string => {
	const eff = resolveEffectiveCurrency(userCurrency, rates?.default_currency, rates?.fx_rates);
	const conv = convertUsdAmount(amountUsd, eff, rates?.fx_rates);
	return formatEchoCost(conv.amount, conv.currency, locale);
};
