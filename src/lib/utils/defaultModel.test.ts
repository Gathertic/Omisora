import { describe, expect, it } from 'vitest';
import { pickAutoDefaultModelId } from './defaultModel';

describe('pickAutoDefaultModelId', () => {
	it('prefers a Gemini Flash API model over Ollama and other API models', () => {
		expect(
			pickAutoDefaultModelId([
				{ id: 'llama3.1:8b', owned_by: 'ollama' },
				{ id: 'gpt-5-mini', owned_by: 'openai' },
				{ id: 'gemini-3.5-flash', owned_by: 'openai' }
			])
		).toBe('gemini-3.5-flash');
	});

	it('skips live, TTS and image Gemini variants', () => {
		expect(
			pickAutoDefaultModelId([
				{ id: 'gemini-3.8-live', owned_by: 'openai' },
				{ id: 'gemini-2.5-flash-preview-tts', owned_by: 'openai' },
				{ id: 'gemini-2.5-flash-image', owned_by: 'openai' },
				{ id: 'gemini-3.5-flash', owned_by: 'openai' }
			])
		).toBe('gemini-3.5-flash');
	});

	it('prefers full Flash over Flash-Lite', () => {
		expect(
			pickAutoDefaultModelId([
				{ id: 'gemini-3.5-flash-lite', owned_by: 'openai' },
				{ id: 'gemini-3.5-flash', owned_by: 'openai' }
			])
		).toBe('gemini-3.5-flash');
	});

	it('matches on display name and ignores hidden models', () => {
		expect(
			pickAutoDefaultModelId([
				{
					id: 'models/gemini-flash-latest',
					name: 'Gemini Flash Latest',
					owned_by: 'openai',
					info: { meta: { hidden: true } }
				},
				{ id: 'custom-1', name: 'Gemini 3 Flash', owned_by: 'openai' }
			])
		).toBe('custom-1');
	});

	it('falls back to the first API model, then to Ollama', () => {
		expect(
			pickAutoDefaultModelId([
				{ id: 'llama3.1:8b', owned_by: 'ollama' },
				{ id: 'gpt-5-mini', owned_by: 'openai' }
			])
		).toBe('gpt-5-mini');
		expect(pickAutoDefaultModelId([{ id: 'llama3.1:8b', owned_by: 'ollama' }])).toBe(
			'llama3.1:8b'
		);
	});

	it('never auto-selects machine agents and handles empty lists', () => {
		expect(pickAutoDefaultModelId([{ id: 'agent:codex', owned_by: 'machine' }])).toBeUndefined();
		expect(pickAutoDefaultModelId([])).toBeUndefined();
	});
});
