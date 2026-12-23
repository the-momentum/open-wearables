<script lang="ts">
	import RefreshCw from '@lucide/svelte/icons/refresh-cw';
	import { enhance } from '$app/forms';
	import Alert from '#lib/components/ui/Alert.svelte';
	import Button from '#lib/components/ui/Button.svelte';
	import Card from '#lib/components/ui/Card.svelte';
	import NumberField from '#lib/components/ui/NumberField.svelte';
	import Segmented from '#lib/components/ui/Segmented.svelte';
	import { CAPTION, MICRO } from '#lib/components/ui/typography.ts';
	import { createSubmitFlag, messageFrom } from '#lib/utils/forms.svelte.ts';
	import type { AppHealthTypeGroup, InstanceSettings } from '#lib/server/instance.ts';
	import HealthTypePicker from './HealthTypePicker.svelte';

	/** Which health data the Connect app asks a phone for, and how far back its first sync reads. */
	let {
		settings,
		groups,
		form
	}: {
		settings: InstanceSettings;
		/** Null when the catalog could not be loaded. */
		groups: AppHealthTypeGroup[] | null;
		form: { action?: string; message?: string; saved?: boolean } | null | undefined;
	} = $props();

	const submit = createSubmitFlag();

	const allTypes = $derived((groups ?? []).flatMap((group) => group.types));
	const PRESETS = [30, 90, 365];

	// Writable deriveds: edited freely, reset to the saved values when the page data reloads.
	let typesMode = $derived(settings.app_health_types ? 'chosen' : 'all');
	let chosen = $derived(settings.app_health_types ?? allTypes);
	let historyMode = $derived(
		settings.app_sync_days_back === null
			? 'all'
			: PRESETS.includes(settings.app_sync_days_back)
				? String(settings.app_sync_days_back)
				: 'custom'
	);
	let customDays = $derived<number | null>(settings.app_sync_days_back);

	const daysBack = $derived(
		historyMode === 'all' ? null : historyMode === 'custom' ? customDays : Number(historyMode)
	);
	const typesValue = $derived(typesMode === 'all' ? null : chosen);
	const noTypes = $derived(typesMode === 'chosen' && chosen.length === 0);
	// An empty box would be saved as null, which is all history.
	const noDays = $derived(historyMode === 'custom' && !customDays);

	const message = $derived(messageFrom(form, 'saveSync'));
	const saved = $derived(form?.action === 'saveSync' && form.saved === true);
</script>

<Card
	icon={RefreshCw}
	title="Synced data"
	description="What the Open Wearables Connect app reads from Apple Health or Health Connect. The app asks for these when a user connects; a phone connected earlier keeps what it already has permission for."
>
	{#if groups}
		<form
			method="POST"
			action="?/saveSync"
			class="flex flex-col gap-5"
			use:enhance={submit.enhance}
		>
			{#if message}
				<Alert>{message}</Alert>
			{/if}

			<input type="hidden" name="app_health_types" value={JSON.stringify(typesValue)} />
			<input type="hidden" name="app_sync_days_back" value={daysBack ?? ''} />

			<div class="flex flex-col gap-2">
				<span class={CAPTION}>Data types</span>
				<Segmented
					label="Data types"
					items={[
						{ value: 'all', label: 'Everything the app supports' },
						{ value: 'chosen', label: 'Only these' }
					]}
					selected={typesMode}
					onselect={(value) => (typesMode = value)}
				/>
				{#if typesMode === 'chosen'}
					<p class={MICRO}>
						{chosen.length} of {allTypes.length} types. Types added to the app later are not asked for
						until you pick them.
					</p>
					<HealthTypePicker {groups} bind:chosen />
				{:else}
					<p class={MICRO}>
						Includes types added in later app versions. The user can still turn single types off in
						the phone's permission screen.
					</p>
				{/if}
			</div>

			<div class="flex flex-col gap-2">
				<span class={CAPTION}>History</span>
				<Segmented
					label="History"
					items={[
						{ value: 'all', label: 'All' },
						...PRESETS.map((days) => ({ value: String(days), label: `${days} days` })),
						{ value: 'custom', label: 'Custom' }
					]}
					selected={historyMode}
					onselect={(value) => (historyMode = value)}
				/>
				{#if historyMode === 'custom'}
					<NumberField label="Days back" min={1} max={3650} unit="days" bind:value={customDays} />
				{/if}
				<p class={MICRO}>
					How far back the first sync reads. All history can be years of data and take a while on
					the phone. Later syncs only send what is new.
				</p>
			</div>

			<div class="flex items-center justify-end gap-3">
				{#if saved && !submit.submitting}<span class={MICRO} role="status">Saved</span>{/if}
				<Button type="submit" disabled={submit.submitting || noTypes || noDays}>
					{submit.submitting ? 'Saving…' : 'Save'}
				</Button>
			</div>
		</form>
	{:else}
		<Alert tone="warning">The data types could not be loaded. Reload the page to try again.</Alert>
	{/if}
</Card>
