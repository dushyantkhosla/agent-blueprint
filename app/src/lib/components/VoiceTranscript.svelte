<script lang="ts">
  import { renderMarkdown } from '$lib/markdown';
  import type { VoiceDisplayPiece } from '$lib/voice/written-answer';

  let { pieces, onTap }: { pieces: VoiceDisplayPiece[]; onTap: (id: number) => void } = $props();
  let container: HTMLDivElement;

  $effect(() => {
    if (!container) return;
    // Parse the entire section at once so block syntax and formatting spanning
    // sentence boundaries are not broken by the gateway's sentence offsets.
    container.innerHTML = renderMarkdown(pieces.map((piece) => piece.text).join(''));
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    const nodes: Text[] = [];
    while (walker.nextNode()) nodes.push(walker.currentNode as Text);

    // Match visible sentence text back onto rendered text nodes. A sentence may
    // cross inline elements, so each matching text-node fragment gets a control.
    const positions: { node: Text; offset: number }[] = [];
    let visible = '';
    for (const node of nodes) {
      for (let offset = 0; offset < node.data.length; offset++) {
        const char = node.data[offset]!;
        if (/\s/.test(char)) {
          if (!visible || visible.endsWith(' ')) continue;
          visible += ' ';
        } else {
          visible += char;
        }
        positions.push({ node, offset });
      }
    }

    const matches: { node: Text; start: number; end: number; id: number; active: boolean }[] = [];
    let cursor = 0;
    for (const piece of pieces) {
      const sample = document.createElement('div');
      sample.innerHTML = renderMarkdown(piece.text);
      const text = (sample.textContent ?? '').replace(/\s+/g, ' ').trim();
      if (!text) continue;
      const start = visible.indexOf(text, cursor);
      if (start < 0) continue;
      cursor = start + text.length;
      if (piece.sentenceId === null) continue;
      for (let i = start; i < cursor; i++) {
        const pos = positions[i];
        if (!pos) continue;
        const last = matches[matches.length - 1];
        if (last && last.node === pos.node && last.id === piece.sentenceId && last.end === pos.offset) {
          last.end++;
        } else {
          matches.push({ node: pos.node, start: pos.offset, end: pos.offset + 1, id: piece.sentenceId, active: piece.active });
        }
      }
    }
    for (const match of matches.reverse()) {
      const range = document.createRange();
      range.setStart(match.node, match.start);
      range.setEnd(match.node, match.end);
      const span = document.createElement('span');
      span.className = `cursor-pointer rounded transition hover:bg-muted/60${match.active ? ' bg-primary/15 font-medium text-foreground' : ''}`;
      span.setAttribute('role', 'button');
      span.tabIndex = 0;
      span.dataset.sentenceId = String(match.id);
      span.addEventListener('click', () => onTap(match.id));
      span.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          onTap(match.id);
        }
      });
      range.surroundContents(span);
    }
  });
</script>

<div class="markdown" bind:this={container}></div>
