import { SvelteMap } from 'svelte/reactivity';
import type { Method } from './research';

export interface Policy {
	deep?: boolean;
	fullText?: boolean;
	resumeStandard?: boolean;
	tools: Method[];
	sites: string[];
}
interface Grant {
	policy: Policy;
	controller: AbortController;
}

// Keep permission separate from exportable chat data. Never restore an invalid
// filter as unrestricted access.
const key = 'yang.research.chats.v1';
const grants = new SvelteMap<string, Grant>();
try {
	const saved: Record<string, Policy> = JSON.parse(sessionStorage.getItem(key) ?? '{}');
	for (const [id, policy] of Object.entries(saved)) {
		if (!Array.isArray(policy?.tools) || !policy.tools.length ||
			!policy.tools.every(tool => ['web', 'paper', 'doi'].includes(tool))) continue;
		if (!Array.isArray(policy.sites) || policy.sites.length > 12 ||
			!policy.sites.every(site => site && window.YangLookups.site(site) === site)) continue;
		grants.set(id, { policy, controller: new AbortController() });
	}
} catch { /* A browser without storage starts with no grants. */ }

export function access(id: string) {
	return grants.get(id);
}

export function allow(id: string, policy: Policy | null) {
	if (!policy && !grants.has(id)) return;
	grants.get(id)?.controller.abort();
	if (policy) grants.set(id, { policy, controller: new AbortController() });
	else grants.delete(id);
	try {
		sessionStorage.removeItem(key);
		if (grants.size) {
			const saved = Object.fromEntries(Array.from(grants, ([id, grant]) => [id, grant.policy]));
			sessionStorage.setItem(key, JSON.stringify(saved));
		}
	} catch { /* In-memory permissions still work in private sessions. */ }
}
