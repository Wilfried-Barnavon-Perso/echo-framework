// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export type DiffLineKind = 'equal' | 'added' | 'removed';

export interface VersionDiffLine {
	kind: DiffLineKind;
	text: string;
	oldLine: number | null;
	newLine: number | null;
}

const MAX_LCS_CELLS = 400_000;

function splitLines(value: string): string[] {
	if (value.length === 0) return [];
	return value.replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n');
}

/**
 * Clean-room line-level diff based on common prefix/suffix trimming and LCS DP.
 */
export function computeVersionDiff(oldText: string, newText: string): VersionDiffLine[] {
	const oldLines = splitLines(oldText);
	const newLines = splitLines(newText);

	if (oldLines.length === 0 && newLines.length === 0) {
		return [];
	}

	let prefix = 0;
	const minLen = Math.min(oldLines.length, newLines.length);
	while (prefix < minLen && oldLines[prefix] === newLines[prefix]) {
		prefix += 1;
	}

	let oldEnd = oldLines.length;
	let newEnd = newLines.length;
	while (oldEnd > prefix && newEnd > prefix && oldLines[oldEnd - 1] === newLines[newEnd - 1]) {
		oldEnd -= 1;
		newEnd -= 1;
	}

	const result: VersionDiffLine[] = [];

	for (let i = 0; i < prefix; i += 1) {
		result.push({ kind: 'equal', text: oldLines[i], oldLine: i + 1, newLine: i + 1 });
	}

	const midOld = oldLines.slice(prefix, oldEnd);
	const midNew = newLines.slice(prefix, newEnd);
	const m = midOld.length;
	const n = midNew.length;

	if (m === 0) {
		for (let j = 0; j < n; j += 1) {
			result.push({ kind: 'added', text: midNew[j], oldLine: null, newLine: prefix + j + 1 });
		}
	} else if (n === 0) {
		for (let i = 0; i < m; i += 1) {
			result.push({ kind: 'removed', text: midOld[i], oldLine: prefix + i + 1, newLine: null });
		}
	} else if (m * n > MAX_LCS_CELLS) {
		// Guard memory on very large prompts: emit removed then added block.
		for (let i = 0; i < m; i += 1) {
			result.push({ kind: 'removed', text: midOld[i], oldLine: prefix + i + 1, newLine: null });
		}
		for (let j = 0; j < n; j += 1) {
			result.push({ kind: 'added', text: midNew[j], oldLine: null, newLine: prefix + j + 1 });
		}
	} else {
		const width = n + 1;
		const dp = new Int32Array((m + 1) * width);

		for (let i = m - 1; i >= 0; i -= 1) {
			const rowOffset = i * width;
			const nextRowOffset = (i + 1) * width;
			for (let j = n - 1; j >= 0; j -= 1) {
				if (midOld[i] === midNew[j]) {
					dp[rowOffset + j] = dp[nextRowOffset + j + 1] + 1;
				} else {
					const down = dp[nextRowOffset + j];
					const right = dp[rowOffset + j + 1];
					dp[rowOffset + j] = down >= right ? down : right;
				}
			}
		}

		let i = 0;
		let j = 0;
		while (i < m && j < n) {
			if (midOld[i] === midNew[j]) {
				result.push({
					kind: 'equal',
					text: midOld[i],
					oldLine: prefix + i + 1,
					newLine: prefix + j + 1
				});
				i += 1;
				j += 1;
			} else if (dp[(i + 1) * width + j] >= dp[i * width + (j + 1)]) {
				result.push({
					kind: 'removed',
					text: midOld[i],
					oldLine: prefix + i + 1,
					newLine: null
				});
				i += 1;
			} else {
				result.push({
					kind: 'added',
					text: midNew[j],
					oldLine: null,
					newLine: prefix + j + 1
				});
				j += 1;
			}
		}

		while (i < m) {
			result.push({ kind: 'removed', text: midOld[i], oldLine: prefix + i + 1, newLine: null });
			i += 1;
		}
		while (j < n) {
			result.push({ kind: 'added', text: midNew[j], oldLine: null, newLine: prefix + j + 1 });
			j += 1;
		}
	}

	const suffixLen = oldLines.length - oldEnd;
	for (let k = 0; k < suffixLen; k += 1) {
		result.push({
			kind: 'equal',
			text: oldLines[oldEnd + k],
			oldLine: oldEnd + k + 1,
			newLine: newEnd + k + 1
		});
	}

	return result;
}
