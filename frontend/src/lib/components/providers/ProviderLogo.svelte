<script lang="ts">
	import type { ProviderBrand } from '#lib/providers/labels.ts';
	import { publicApiUrl } from '#lib/config/public-api.ts';
	import ProviderMark from './ProviderMark.svelte';
	import { cn } from '#lib/utils/cn.ts';

	let {
		provider,
		size = 'sm'
	}: {
		/** Whatever carries a logo - an OAuth catalogue entry or a settings row. */
		provider: ProviderBrand;
		size?: 'xs' | 'sm' | 'md' | 'lg';
	} = $props();

	// Static files on the API, so a browser can fetch them even though the
	// session cookie never goes there. Falls back if one 404s.
	let broken = $state(false);
	const base = publicApiUrl();
	const src = $derived(base && provider.icon_url ? `${base}${provider.icon_url}` : '');

	// xs-md are the design's tiles; lg is for the pairing page.
	const TILE = {
		xs: 'size-6 rounded-md shadow-elevation-xs',
		sm: 'size-10 rounded-lg shadow-elevation-xs',
		md: 'size-12 rounded-xl shadow-elevation-s',
		lg: 'size-16 rounded-xl shadow-elevation-xs'
	} as const;
	const PAD = { xs: 'p-0.75', sm: 'p-1.25', md: 'p-1.5', lg: 'p-2.5' } as const;
	const MARK = { xs: 'sm', sm: 'md', md: 'tile', lg: 'lg' } as const;
</script>

{#if src && !broken}
	<!-- A white square for every logo, as the old dashboard had: brand marks are
	     drawn for a light ground, and one shape per row is what makes roundels
	     and wordmarks read as one set. The ring is what shows it on a white card. -->
	<span
		class={cn(
			'grid shrink-0 place-items-center bg-white ring-1 ring-border',
			TILE[size],
			PAD[size]
		)}
	>
		<img {src} alt="" onerror={() => (broken = true)} class="size-full object-contain" />
	</span>
{:else}
	<!-- In the logo's tile, so a provider without one keeps the row's shape. -->
	<ProviderMark
		provider={provider.provider}
		label={provider.name}
		size={MARK[size]}
		class={cn('ring-1 ring-border', TILE[size])}
	/>
{/if}
