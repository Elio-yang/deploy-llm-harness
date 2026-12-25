import { getContext, setContext } from 'svelte';

export type ImageModel = 'image' | 'moss';
export type PrivateModel = 'mistral' | ImageModel;

interface Controls {
	readonly active: boolean;
	readonly deep: boolean;
	chooseModel(): void;
	chooseThinking(): void;
	openWorkspace(model?: PrivateModel): void;
	requestDeep?: () => void;
}

// The slash command and the quick buttons share one picker and one consent dialog.
const key = Symbol('Qwen composer controls');
export const provideControls = (controls: Controls) => setContext(key, controls);
export const useControls = () => getContext<Controls | undefined>(key);
