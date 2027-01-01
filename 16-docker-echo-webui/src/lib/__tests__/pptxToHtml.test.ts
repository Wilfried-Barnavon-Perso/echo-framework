// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import JSZip from 'jszip';
import { DOMParser as XmlDomParser } from '@xmldom/xmldom';
import { describe, expect, it } from 'vitest';
import { pptxToImages, pptxToSlides } from '$lib/utils/pptxToHtml';

async function buildMinimalPptx(): Promise<Uint8Array> {
	const zip = new JSZip();
	zip.file(
		'ppt/slides/slide1.xml',
		`<?xml version="1.0" encoding="UTF-8"?>
		<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
			<p:cSld>
				<p:spTree>
					<p:sp>
						<p:txBody>
							<a:p><a:r><a:t>ECHO Architecture</a:t></a:r></a:p>
							<a:p><a:r><a:t>Sovereign rendering</a:t></a:r></a:p>
						</p:txBody>
					</p:sp>
				</p:spTree>
			</p:cSld>
		</p:sld>`
	);
	zip.file(
		'ppt/slides/_rels/slide1.xml.rels',
		`<?xml version="1.0" encoding="UTF-8"?>
		<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
			<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image1.png"/>
		</Relationships>`
	);
	zip.file('ppt/media/image1.png', Uint8Array.from([137, 80, 78, 71, 13, 10, 26, 10]));
	zip.file(
		'ppt/notesSlides/notesSlide1.xml',
		`<?xml version="1.0" encoding="UTF-8"?>
		<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
			<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Speaker note</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld>
		</p:notes>`
	);
	return zip.generateAsync({ type: 'uint8array' });
}

describe('pptxToHtml', () => {
	it('extracts slides, text, embedded images, and notes from a minimal PPTX zip', async () => {
		const buffer = await buildMinimalPptx();
		const parser = new XmlDomParser() as unknown as {
			parseFromString(input: string, mimeType: string): Document;
		};

		const slides = await pptxToSlides(buffer, { domParser: parser });
		expect(slides).toHaveLength(1);
		expect(slides[0].title).toBe('ECHO Architecture');
		expect(slides[0].paragraphs).toEqual(['ECHO Architecture', 'Sovereign rendering']);
		expect(slides[0].notes).toBe('Speaker note');
		expect(slides[0].images[0]).toMatch(/^data:image\/png;base64,/);
		expect(slides[0].html).toContain('<h3>ECHO Architecture</h3>');

		const images = await pptxToImages(buffer, { domParser: parser });
		expect(images).toHaveLength(1);
	});

	it('contains zero imports from ./comments/*', () => {
		const source = readFileSync(resolve(process.cwd(), 'src/lib/utils/pptxToHtml.ts'), 'utf8');
		expect(source).not.toMatch(/\.\/comments\//);
	});
});
