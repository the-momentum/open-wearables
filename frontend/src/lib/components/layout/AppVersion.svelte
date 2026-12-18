<script lang="ts">
	import { TINY } from '#lib/components/ui/typography.ts';
</script>

<!-- tabular-nums keeps the value from shifting between releases. -->
<div class="mt-2 flex items-center justify-between px-3 {TINY}">
	<span class="text-muted-foreground">Version</span>
	<span class="font-mono text-foreground tabular-nums">{__APP_VERSION__}</span>
</div>
