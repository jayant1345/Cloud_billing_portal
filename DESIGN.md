# Design System: CloudBill Portal

## 1. Visual Theme & Atmosphere
A luminous, serene, light-mode financial control plane designed with Swiss editorial clarity and understated architectural elegance. Surfaces feel like crisp gallery paper and finely milled frosted porcelain — breathable, uncluttered, and reassuring for high-trust cloud infrastructure billing and client payments.
- **Density:** Daily App Balanced (5/10) with high-clarity financial tables and generous breathing room
- **Variance:** Offset Asymmetric (6/10) — structured sidebar rail on admin views, asymmetric 7/5 split on the public client payment portal
- **Motion:** Fluid CSS (6/10) — crisp spring-inspired transitions (`cubic-bezier(0.22, 1, 0.36, 1)`), subtle tactile elevation shifts, zero gimmicks

## 2. Color Palette & Roles
Strict cool-neutral architectural light palette with a single deep refined accent. Zero purple/neon gradients. Zero pure black (`#000000`).
- **Porcelain Canvas** (`#F8FAFC`) — Primary application canvas background
- **Pure Alabaster Surface** (`#FFFFFF`) — Elevated cards, invoice sheets, forms, and modal surfaces
- **Soft Mist Well** (`#F1F5F9`) — Secondary tinted wells, sidebar hover pills, table header bands, code chips
- **Obsidian Slate** (`#0F172A`) — Primary headings, key financial figures, high-contrast labels
- **Graphite Ink** (`#334155`) — Primary body copy and table cell values
- **Muted Slate** (`#64748B`) — Secondary metadata, timestamps, helper copy, subtle icons
- **Hairline Border** (`#E2E8F0`) — 1px structural borders, table dividers, card outlines
- **Deep Coastal Teal** (`#0F766E`) — Singular primary brand accent for primary CTAs, active navigation state, focus rings, and invoice payment triggers (hover: `#115E59`, subtle surface tint: `#F0FDFA`, border tint: `#CCFBF1`)
- **Semantic Status Tokens (Restrained Tints):**
  - Paid / Verified: Deep Emerald Ink (`#047857`) on Mint Whisper (`#ECFDF5`) with `#A7F3D0` border
  - Pending / Sent: Warm Amber Ink (`#B45309`) on Cream Whisper (`#FFFBEB`) with `#FDE68A` border
  - Draft / Neutral: Slate Ink (`#475569`) on Mist (`#F1F5F9`) with `#CBD5E1` border
  - Overdue / Alert: Crimson Ink (`#BE123C`) on Rose Whisper (`#FFF1F2`) with `#FECDD3` border

## 3. Typography Rules
- **Display & Headings:** `Geist` (fallback `Plus Jakarta Sans`, sans-serif) — tight letter-spacing (`-0.025em`), medium-to-semibold weights (`500`, `600`, `700`), clear typographic hierarchy driven by contrast and spacing rather than oversized banners
- **Body:** `Geist` (sans-serif) — `14px`–`15px`, relaxed line-height (`1.55`), max `65ch` for explanatory prose
- **Financial & Technical Mono:** `JetBrains Mono` (monospace) — mandatory for all currency totals (`₹`, `$`), FX rates, token counts, Railway project IDs, UUID payment tokens, invoice numbers, and webhook timestamps (`font-variant-numeric: tabular-nums`)
- **Banned:** `Inter`, generic serifs (`Times New Roman`, `Georgia`), decorative scripts, uppercase shouting labels with artificial `//` separators

## 4. Component Stylings
- **Buttons:** Clean `10px` radius, `40px`–`44px` height, crisp 1px borders. Primary buttons use Deep Coastal Teal (`#0F766E`) fill with white text and subtle soft-tinted shadow (`0 1px 2px rgba(15, 118, 110, 0.18)`), translating `-1px` on hover and `0px` on active press. Secondary buttons use Pure Alabaster (`#FFFFFF`) with `#E2E8F0` border and `#0F172A` text. No neon glows.
- **Cards & Containers:** Pure Alabaster (`#FFFFFF`) with `16px` rounded corners, 1px Hairline Border (`#E2E8F0`), and ultra-diffused tinted shadow (`0 1px 3px rgba(15, 23, 42, 0.04), 0 8px 24px rgba(15, 23, 42, 0.03)`). For dense lists and invoice breakdowns, prefer crisp horizontal hairline dividers over nested box-in-box cards.
- **Navigation Rail (Admin):** Fixed `256px` left sidebar on Pure Alabaster (`#FFFFFF`) separated by a 1px `#E2E8F0` border, refined wordmark with subtle geometric teal emblem, quiet section grouping, active link highlighted in Teal Whisper (`#F0FDFA`) with Deep Coastal Teal text and a crisp left indicator bar.
- **Data Tables:** Generous row padding (`14px 16px`), subtle `#F8FAFC` header strip with `12px` medium `#64748B` column titles, right-aligned tabular monospace numbers, delicate hover highlight (`#F8FAFC`), clean pill status badges.
- **Forms & Inputs:** Clear label positioned above the field, `42px` height, `10px` radius, `#FFFFFF` fill, `#CBD5E1` border, smooth `#0F766E` focus ring (`0 0 0 3px rgba(15, 118, 110, 0.12)`), helper text and inline validation below.
- **Public Payment Sheet (`/pay/<token>`):** Editorial paper-invoice aesthetic centered inside a `1120px` max-width asymmetric 2-column layout: left 7-column itemized project breakdown sheet (Railway compute USD, AI Studio token usage USD, FX conversion, markup, monthly dev retainer, one-time items, GST) and right 5-column sticky payment summary card with active gateway badge (Razorpay / Cashfree), amount due in INR, secure verification notice, and PDF receipt download once paid.

## 5. Layout Principles
- CSS Grid-first layout with max-width containment (`1360px` admin content area, `1120px` public payment view)
- Avoid repetitive 3-equal-card horizontal rows: use asymmetric 4-metric KPI strips (`2fr 1.2fr 1.2fr 1.2fr`) or 2-column split workbenches (`7fr 5fr`)
- Full-height views use `min-height: 100dvh`
- Responsive mobile collapse below `768px` to clean single-column flow with collapsible sidebar drawer and horizontally scrollable table wrappers (never page-level horizontal overflow)

## 6. Motion & Interaction
- Transitions strictly on `transform`, `opacity`, `background-color`, and `border-color` using `cubic-bezier(0.22, 1, 0.36, 1)`
- Subtle staggered entrance (`40ms` per card) on dashboard load
- Gentle pulsing status dot for live Mock/Live gateway & Railway sync indicators
- Instant tactile feedback on gateway toggle switches, sync buttons, and invoice approval actions

## 7. Anti-Patterns (Strictly Banned)
- No emojis anywhere in the interface (use crisp Lucide/SVG line icons only)
- No dark mode or heavy charcoal hero banners — strictly luminous light theme
- No purple/indigo AI gradients, neon glows, or glassmorphic rainbow blobs
- No `Inter` font or generic serif fonts
- No pure `#000000` black
- No fabricated vanity stats or AI marketing clichés ("Elevate", "Seamless", "Next-Gen")
- No generic placeholder names ("John Doe", "Acme Corp")
