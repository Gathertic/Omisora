// Omisora auto-default chat model selection.
//
// Used only when no explicit/manual/default preference matched (see
// resolveDefaultModelIds in ./index.ts): a fresh chat should land on a
// fast Gemini Flash API model when one is connected, instead of whatever
// model happens to sort first. Manual selection, the user's saved
// default, and admin DEFAULT_MODELS always win over this helper.

export type DefaultModelCandidate = {
	id: string;
	name?: string;
	owned_by?: string;
	info?: { meta?: { hidden?: boolean } };
};

// Live/TTS/image variants are not general chat models.
const NON_CHAT_VARIANT = /(live|tts|image|imagen|audio|embedding)/i;

const isGeminiFlashChatModel = (model: DefaultModelCandidate): boolean => {
	const label = `${model.id} ${model.name ?? ''}`;
	return /gemini/i.test(label) && /flash/i.test(label) && !NON_CHAT_VARIANT.test(label);
};

/**
 * Pick the automatic default model id:
 * 1. a Gemini Flash chat model from an API connection (non-live/TTS/image;
 *    full Flash preferred over Flash-Lite),
 * 2. otherwise the first API-connection model,
 * 3. otherwise the first available model (e.g. Ollama).
 * Hidden models and machine/terminal agents are never auto-selected.
 */
export const pickAutoDefaultModelId = (
	models: DefaultModelCandidate[]
): string | undefined => {
	const visible = models.filter(
		(model) =>
			!model.info?.meta?.hidden && model.owned_by !== 'machine' && model.owned_by !== 'terminal'
	);
	if (!visible.length) return undefined;

	const apiModels = visible.filter((model) => model.owned_by !== 'ollama');
	const flashModels = apiModels.filter(isGeminiFlashChatModel);
	const flash =
		flashModels.find((model) => !/lite/i.test(`${model.id} ${model.name ?? ''}`)) ??
		flashModels[0];
	if (flash) return flash.id;

	return (apiModels[0] ?? visible[0]).id;
};
