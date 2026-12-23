import type { DnaPick } from "./types";
import {
  compileSlateFilters,
  filtersKey,
  picksKey,
  type SlateFilters,
} from "../tryon/slate.ts";

export type MirrorSyncState = {
  picksKey: string;
  filterKey: string;
};

export type MirrorSyncReply = {
  /** envelope reply type (payload.type) */
  type?: string;
  /** card type (payload.card.type) */
  cardType?: string;
  /** ranked sku ids from the reply */
  topSkus?: string[];
  /** authoritative chat/voice constraint state */
  activeConstraints?: unknown;
};

export type MirrorSyncDecision = {
  state: MirrorSyncState;
  filters: SlateFilters;
  /** recommendation picks from this reply should replace the Mirror chat-picks channel */
  adoptPicks: boolean;
  /** the user's latest request explicitly changed filters or picks */
  explicitChange: boolean;
};

const RECO_CARD_TYPES = new Set(["dna", "explore"]);

export function initialMirrorSync(activeConstraints?: unknown, dnaPicks?: DnaPick[]): MirrorSyncState {
  return {
    picksKey: picksKey(dnaPicks),
    filterKey: filtersKey(compileSlateFilters(activeConstraints)),
  };
}

/**
 * Decide how a chat/voice reply may touch the Mirror slate.
 *
 * - Visual constraint changes always follow the authoritative active constraints.
 * - Retrieval picks are only adopted from recommendation cards (dna / explore).
 * - Non-recommendation turns (ordering, delivery, prescription, confirmations) never
 *   touch picks or the selected frame.
 * - A reply that repeats the picks and filters already on screen changes nothing, so
 *   the current slate order and selection stay put.
 */
export function decideMirrorSync(prev: MirrorSyncState, reply: MirrorSyncReply): MirrorSyncDecision {
  const filters = compileSlateFilters(reply.activeConstraints);
  const nextFilterKey = filtersKey(filters);
  const filterChanged = nextFilterKey !== prev.filterKey;

  const skus = (reply.topSkus ?? []).filter(
    (s): s is string => typeof s === "string" && s.length > 0
  );
  const incomingPicksKey = picksKey(skus.map((sku_id) => ({ sku_id })));
  const isRecommendation =
    RECO_CARD_TYPES.has(reply.cardType ?? "") || RECO_CARD_TYPES.has(reply.type ?? "");

  const adoptPicks =
    isRecommendation && skus.length > 0 && (incomingPicksKey !== prev.picksKey || filterChanged);

  return {
    state: {
      picksKey: adoptPicks ? incomingPicksKey : prev.picksKey,
      filterKey: nextFilterKey,
    },
    filters,
    adoptPicks,
    explicitChange: filterChanged || adoptPicks,
  };
}
