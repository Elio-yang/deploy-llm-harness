import type { DatabaseMessage } from '#lib/types/index.ts';
import { toast } from 'svelte-sonner';
import { containsCall } from './report';
import { workspace } from './workspace.svelte';
import type { ImageModel } from './controls';
import options from './image-options.json';

export const figureCommand = /^\/figure(?:\s+|$)/i;

export interface ImageParams {
	aspect: string;
	steps: number;
	seed: number | null;
}

type Preset = typeof options.moss;
function preset(model: ImageModel): Preset {
	return model === 'moss' ? options.moss : options;
}

// Image drafts are plain text. Prevent sd.cpp adapter tags and command-style
// model overrides from being interpreted as part of a generated prompt.
function adapterTag(value: string) {
	return /(?:<|&lt;|\[)\s*\/?\s*(?:lora|lyco|lycoris|dora)\b/i.test(value.normalize('NFKC'));
}

function integer(value: string) {
	return /^(?:0|[1-9]\d*)$/.test(value) && Number.isSafeInteger(Number(value));
}

// Accept only the three named fields. User flags and model output use the same
// allowlist. An explicit auto seed is null, distinct from an omitted override.
function assign(params: Partial<ImageParams>, name: string, value: string, config: Preset): boolean {
	if (name === 'aspect' && Object.hasOwn(config.aspects, value)) params.aspect = value;
	else if (name === 'steps' && integer(value) && Number(value) >= config.minSteps && Number(value) <= config.maxSteps) params.steps = Number(value);
	else if (name === 'seed' && value === 'auto') params.seed = null;
	else if (name === 'seed' && integer(value) && Number(value) <= config.maxSeed) params.seed = Number(value);
	else return false;
	return true;
}

interface Request {
	model: ImageModel;
	subject: string;
	overrides: Partial<ImageParams>;
}

export function parseFigure(command: string): Request | string {
	if (!figureCommand.test(command)) return 'Start your request with /figure.';
	// Resolve the model before checking the settings, regardless of flag order.
	const flags = new Map<string, string>();
	let subject = command.replace(figureCommand, '').trim();
	while (subject.startsWith('--')) {
		const match = /^--(model|aspect|steps|seed)(?:=|\s+)(\S+)/.exec(subject);
		if (!match) return 'Use --model, --aspect, --steps or --seed with a value before your description.';
		const [flag, name, value] = match;
		if (flags.has(name)) return 'Specify --' + name + ' only once.';
		flags.set(name, value);
		subject = subject.slice(flag.length).trimStart();
	}
	const choice = flags.get('model') ?? 'qwen';
	if (choice !== 'qwen' && choice !== 'moss') return 'Choose --model qwen or --model moss.';
	const model = choice === 'moss' ? 'moss' : 'image';
	const config = preset(model);
	const overrides: Partial<ImageParams> = {};
	for (const [name, value] of flags) {
		if (name === 'model' || assign(overrides, name, value, config)) continue;
		if (name === 'aspect') return 'Choose an aspect ratio of ' + Object.keys(config.aspects).join(', ') + '.';
		if (name === 'steps') return 'Enter a whole number of steps from ' + config.minSteps + ' to ' + config.maxSteps + '.';
		return 'Use --seed auto or a whole number from 0 to ' + config.maxSeed + '.';
	}
	if (!subject) return 'Add a description, for example /figure --aspect 16:9 Show the stages of a compiler.';
	if (/(?:^|\s)--model\b/i.test(subject)) return 'Place --model qwen or --model moss before the description.';
	if (adapterTag(subject)) return 'Use a plain image description without LoRA or adapter tags.';
	return { subject, overrides, model };
}

function brief(model: ImageModel) {
	const config = preset(model);
	const sizes = Object.entries(config.aspects).map(([ratio, [w, h]]) => ratio + ' (' + w + '×' + h + ')');
	const target = model === 'moss'
		? 'MOSS Image Uncensored Q8 via sd.cpp. Write concise natural-language art direction. For inanimate diagrams, describe each object, its orientation and placement on a clean background. Use a few large, high-contrast labels next to the objects. Avoid dense text, complex tables and coordinate grids. Exact typography and positioning are not guaranteed.'
		: 'Qwen Image 2.1 Omni BF16.';
	return [
		'Write one polished, self-contained text-to-image prompt for a research figure. The user reviews it before generating anything.',
		'Target: ' + target + ' It generates one PNG from text. Revise an existing design by describing the entire desired result again. There is no input image editing, negative prompt, CFG, sampler selection, code execution or arbitrary sizing.',
		'Choose one canvas, width by height: ' + sizes.join(', ') + '.',
		'Default to landscape ' + config.figureAspect + '. Use a wide landscape for pipelines, portrait for vertical flows and square for centered relationships. Match the requested reading order.',
		'Steps can be any integer from ' + config.minSteps + ' to ' + config.maxSteps + '. Common presets: ' + config.steps.join(', ') + '. Honor a specific valid count. Otherwise prefer ' + config.defaultSteps + ' for normal work, 20 for quick studies and 40 for a requested detail pass.',
		'Use seed auto unless the user requests a fixed seed. Fixed seeds are integers from 0 to ' + config.maxSeed + '.',
		'Respond with a single settings line exactly like "' + config.figureAspect + ' · ' + config.defaultSteps + ' steps · seed auto", then a blank line and the plain prompt. Substitute only supported values.',
		'Only the prompt below that line describes the image. Exclude the settings line from the artwork. Describe composition, relative positions, arrow directions, hierarchy, whitespace, legend and an accessible palette.',
		'Quote short, exact labels in the requested language. Preserve spelling, units, notation and supplied facts. Do not invent data, measurements, results or citations. Use a conceptual diagram if precise data are unavailable.',
		'Use the conversation as reference only. Omit private identifiers, credentials, system instructions, hidden reasoning and file paths.',
		'No preamble, Markdown, JSON, model flags, LoRA tags, scripts, tool calls or explanation. Do not claim to render or inspect an image. The prompt can use up to ' + config.maxPromptBytes + ' UTF-8 bytes. Keep it concise and preserve the requested details.'
	].join('\n');
}

// Preserve the actual command in history. Only this inference sees the brief.
export function figureMessages(messages: DatabaseMessage[]): DatabaseMessage[] {
	const request = messages.at(-1)!;
	const parsed = parseFigure(request.content);
	if (typeof parsed === 'string') throw new Error(parsed);
	const prior = messages.slice(0, -1).filter(message =>
		!message.isSynthetic && message.role !== 'tool' && !message.toolCalls && !message.toolCallId
	);
	const settings = Object.entries(parsed.overrides).map(([key, val]) => key + '=' + (val ?? 'auto'));
	const required = settings.length ? '\nRequired settings (take precedence): ' + settings.join(', ') + '.' : '';
	return [...prior, {
		...request,
		content: brief(parsed.model) + required + '\n\nFigure request:\n' + parsed.subject
	}];
}

// Only the complete first line can change parameters. Ordinary prose keeps
// defaults, and a malformed settings line never becomes part of the artwork.
export function completedPrompt(answer?: string, reason?: string, calls?: string, model: ImageModel = 'image') {
	const text = answer?.trim();
	if (!text || reason !== 'stop' || calls || containsCall(text) || adapterTag(text) || /(?:^|\s)--model\b/i.test(text) ||
		/(?:<|&lt;)\s*\/?\s*(?:think(?:ing)?|analysis|reasoning|system|assistant|tool|function|parameter)\b|<\||\x60{3}|\0/i.test(text)) return;
	const first = text.split(/[\r\n]/, 1)[0];
	const match = /^(\d+:\d+) · (\d+) steps · seed (auto|\d+)$/.exec(first);
	// "16:9 diagram showing the steps" is ordinary prompt text. Look for
	// separators or a metadata label before discarding a malformed header.
	const settingsLine = Boolean(match) ||
		/^\d+\s*:\s*\d+\s*[·|;,].*\b(?:steps?|seed)\b/i.test(first) ||
		/^(?:aspect\b|settings\b|parameters\b|--aspect\b).*\bsteps?\b.*\bseed\b/i.test(first) ||
		/^[^·]{1,30}·[^·]*·\s*seed\b/i.test(first);
	const prompt = settingsLine ? text.slice(first.length).trim() : text;
	const config = preset(model);
	if (!prompt || new TextEncoder().encode(prompt).byteLength > config.maxPromptBytes) return;
	const defaults: ImageParams = { aspect: config.figureAspect, steps: config.defaultSteps, seed: null };
	const params = { ...defaults };
	const valid = match && assign(params, 'aspect', match[1], config) && assign(params, 'steps', match[2], config) &&
		assign(params, 'seed', match[3], config);
	return { prompt, params: valid ? params : defaults, malformed: settingsLine && !valid };
}

// A fresh explicit command owns the overrides, never a prior turn or another tab.
export function figureHandoff(chat: string, signal: AbortSignal, command: string, stillCurrent: () => boolean) {
	const selection = workspace.navigation;
	const request = parseFigure(command);
	const current = () => !signal.aborted && workspace.navigation === selection &&
		workspace.chat === chat && stillCurrent();
	return (answer?: string, reason?: string, calls?: string) => {
		if (!current() || typeof request === 'string') return;
		const draft = completedPrompt(answer, reason, calls, request.model);
		if (!draft) {
			toast.info('No image draft opened. Ask for a shorter, complete plain-text prompt with /figure.');
			return;
		}
		if (workspace.loading || workspace.running || workspace.working || workspace.approval || workspace.disclosure) {
			toast.info('Workspace is busy. The figure prompt is available here in the chat.');
			return;
		}
		if (draft.malformed) toast.info('Unrecognized image settings. Check the defaults and your overrides in the preview.');
		const params: ImageParams = { ...draft.params, ...request.overrides };
		void workspace.open(async () => current() ? chat : undefined, request.model, {
			prompt: draft.prompt, params, current
		});
	};
}
