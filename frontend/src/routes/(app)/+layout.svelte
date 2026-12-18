<script lang="ts">
	import { page } from '$app/state';
	import { navLabelFor } from '#lib/config/nav.ts';
	import AppShell from '#lib/components/layout/AppShell.svelte';
	import NavigationProgress from '#lib/components/layout/NavigationProgress.svelte';

	let { children } = $props();

	// Same source as the header, so a new destination gets a tab title for free.
	const title = $derived(navLabelFor(page.url.pathname));
</script>

<svelte:head>
	<title>{title ? `${title} · Open Wearables` : 'Open Wearables'}</title>
</svelte:head>

<NavigationProgress />

<AppShell>
	{@render children()}
</AppShell>
