export type CardType =
  | "options"
  | "explore"
  | "delivery"
  | "clarify"
  | "confirm"
  | "order"
  | "no_match"
  | "recover"
  | "price_changed"
  | "basket_compare"
  | "gold_advice"
  | "offers"
  | "eta_block"
  | "issue_escalation"
  | "security_blocked"
  | "error"
  | string;

export type DnaPick = {
  sku_id: string;
  title?: string;
  brand?: string | null;
  model_name?: string | null;
  image?: string;
  image_url?: string | null;
  price_paise?: number | null;
  shape?: string | null;
  frame_color?: string | null;
  frame_size?: string | null;
  atp_qty?: number;
  score?: number;
  match_pct?: number;
  explanation?: string;
  reasons?: string[];
  delta?: Record<string, number>;
  metrics?: {
    superellipse_n?: number | null;
    aspect_ratio?: number | null;
    rim_thickness_mm?: number | null;
    frame_width_mm?: number | null;
    lightness?: number | null;
    transparent?: boolean;
    finish_type?: string | null;
  };
};

export type OfferItem = {
  code?: string;
  offer_code?: string;
  title?: string;
  gold_required?: boolean;
  valid?: boolean;
};

export type OptionItem = {
  sku_id: string;
  title?: string;
  image_url?: string | null;
  brand?: string;
  frame_color?: string;
  frame_shape?: string;
  frame_size?: string;
  frame_material?: string;
  rating?: number | null;
  total_paise?: number;
  final_payable_paise?: number;
  total_label?: string;
  price_label?: string;
  lens_label?: string;
  eta_label?: string;
  relaxed?: string | boolean | null;
  applied_offers?: OfferItem[];
  badges?: string[];
  explanation?: string;
  match_pct?: number;
};

export type LensSuggestion = {
  lens_type?: string;
  label?: string;
  optional?: boolean;
  auto_charge?: boolean;
  reason?: string;
};

export type LineItem = {
  id?: string;
  num?: number;
  sku_id?: string;
  title?: string;
  wearer_label?: string;
  lens_type?: string;
  lens_label?: string;
  rx_summary?: string | null;
  qty?: number;
  total_paise?: number;
  image_url?: string | null;
};

export type WearerPlanItem = {
  wearer_id?: string;
  label?: string;
  lens_type?: string;
  lens_label?: string;
  rx_status?: string;
  issues?: unknown[];
};

export type GuardChecks = {
  pin_serviceable?: boolean;
  budget_ok?: boolean;
  cod_eligible?: boolean;
};

export type CardField = {
  key: string;
  label?: string;
  hint?: string;
  kind?: string;
  chips?: { label: string; text?: string; action?: string }[];
};

export type CardAction = {
  id: string;
  label: string;
  payment?: string;
};

export type AgentCard = {
  type?: CardType;
  card_type?: string;
  ui_state?: string;
  next_intent?: string;
  fields?: CardField[];
  chips?: { id?: string; label: string; text?: string }[];
  actions?: CardAction[];
  matches?: OptionItem[];
  sku_id?: string;
  title?: string;
  image_url?: string | null;
  city?: string | null;
  serviceable?: boolean;
  in_stock?: boolean;
  stock_qty?: number;
  eta_min_days?: number | null;
  eta_max_days?: number | null;
  frame_paise?: number;
  lens_paise?: number;
  lens_label?: string;
  offer_paise?: number;
  offer_codes?: string[];
  question?: string;
  summary?: string;
  answer?: string;
  message?: string;
  missing?: string[];
  ask?: string;
  failing_field?: string;
  locked?: Record<string, unknown>;
  options?: OptionItem[];
  alternatives?: OptionItem[];
  offers?: OfferItem[];
  items?: LineItem[];
  wearer_plan?: WearerPlanItem[];
  pincode?: string;
  eta_label?: string;
  saved_rx?: Record<string, unknown> | null;
  subtotal_paise?: number | null;
  discount_paise?: number | null;
  gold_consent?: boolean;
  gold_fee_paise?: number;
  gold_discount_paise?: number;
  total_paise?: number;
  total_label?: string;
  final_payable_paise?: number;
  payment_status?: string;
  payment_label?: string;
  guard_checks?: GuardChecks;
  applied_offers?: OfferItem[];
  cart_id?: string;
  idempotent_replay?: boolean;
  reason?: string;
  old_total_paise?: number;
  new_total_paise?: number;
  delta_paise?: number;
  worth_it?: boolean;
  no_gold_total_paise?: number;
  gold_total_paise?: number;
  gold_fee_label?: string;
  cod_max_label?: string;
  basket_a_total_paise?: number;
  basket_b_total_paise?: number;
  basket_a_label?: string;
  basket_b_label?: string;
  gold_savings_paise?: number;
  issues?: unknown[];
  offer_check?: OfferItem[];
  reasons?: string[];
  suggested_sku_id?: string;
  semantic_summary?: string;
  lens_suggestion?: LensSuggestion | null;
  suggested_lens_addon?: string | null;
  top_10_skus?: DnaPick[];
  reference_sku?: string;
  nudge_labels?: string[];
  dna_deltas?: { trait?: string; direction?: number; strength?: number; label?: string; value?: string }[];
  strict_geometry?: boolean;
  [key: string]: unknown;
};

export type ActiveConstraint = {
  label?: string;
  key?: string;
  value?: string;
  text?: string;
  [key: string]: unknown;
};

export type AgentReply = {
  session_id?: string;
  type?: string;
  card?: AgentCard;
  message?: string;
  active_constraints?: ActiveConstraint[];
  suggested_sku_id?: string | null;
  top_10_skus?: DnaPick[];
  reference_sku?: string;
  stage_labels?: { stage?: string; label?: string; ms?: number }[];
  llm?: { calls?: number; tokens?: number; cost_paise?: number };
  usage?: SessionUsage;
  voice?: { cost_paise?: number; stt_paise?: number; tts_paise?: number; stt_seconds?: number; tts_chars?: number };
  latency_ms?: number;
  fast_mode?: boolean;
};

export type SessionUsage = {
  llm_calls: number;
  llm_cost_paise: number;
  voice_cost_paise: number;
  voice_requests: number;
  total_cost_paise: number;
  session_id?: string;
};

export type StageEvent = {
  stage?: string;
  label?: string;
  t?: number;
};

export type ChatMessage = {
  id: string;
  role: "user" | "agent";
  text: string;
  reply?: AgentReply;
  stages?: StageEvent[];
  pending?: boolean;
  streaming?: boolean;
  error?: { title: string; message: string; code?: string; retryText?: string };
  createdAt: number;
};

export type MirrorRx = {
  sph: number;
  cyl: number;
  axis: number;
};
