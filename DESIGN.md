---
name: "JobWatch BD"
description: "A Bengali and English job board for comparing openings and keeping track of application deadlines."
colors:
  green: "#0a6e50"
  green-hover: "#075940"
  wash: "#e7f3ec"
  wash-hover: "#d4ede1"
  focus: "#208267"
  logo-teal: "#004556"
  private: "#315680"
  private-wash: "#edf3fa"
  warning: "#a82a1f"
  warning-wash: "#fff1eb"
  canvas: "#faf9f7"
  surface: "#fff"
  ink: "#0f1419"
  secondary: "#4a5561"
  muted: "#626b76"
  line: "#e7e4de"
  field-line: "#dcd8d0"
typography:
  display:
    fontFamily: "\"Inter Variable\", \"Noto Sans Bengali Variable\", sans-serif"
    fontSize: "clamp(32px, 4vw, 50px)"
    fontWeight: 630
    lineHeight: 1.34
    letterSpacing: "-0.038em"
  headline:
    fontFamily: "\"Inter Variable\", \"Noto Sans Bengali Variable\", sans-serif"
    fontSize: "22px"
    fontWeight: 630
    lineHeight: 1.34
    letterSpacing: "-0.024em"
  title:
    fontFamily: "\"Inter Variable\", \"Noto Sans Bengali Variable\", sans-serif"
    fontSize: "16px"
    fontWeight: 630
    lineHeight: 1.34
    letterSpacing: "-0.014em"
  job-title:
    fontFamily: "\"Inter Variable\", \"Noto Sans Bengali Variable\", sans-serif"
    fontSize: "17px"
    fontWeight: 620
    lineHeight: 1.42
    letterSpacing: "-0.012em"
  body:
    fontFamily: "\"Inter Variable\", \"Noto Sans Bengali Variable\", sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.6
  label:
    fontFamily: "\"Inter Variable\", \"Noto Sans Bengali Variable\", sans-serif"
    fontSize: "13px"
    fontWeight: 550
    lineHeight: 1.6
  button:
    fontFamily: "\"Inter Variable\", \"Noto Sans Bengali Variable\", sans-serif"
    fontSize: "13px"
    fontWeight: 540
    lineHeight: 1.6
  detail:
    fontFamily: "\"Inter Variable\", \"Noto Sans Bengali Variable\", sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.65
rounded:
  link: "6px"
  category: "7px"
  field: "11px"
  button: "12px"
  panel: "18px"
  dialog: "20px"
  chip: "23px"
  action: "30px"
  tab: "42px"
  search: "44px"
  navigation: "50px"
  circle: "50%"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  panel: "22px"
  grid: "28px"
  dialog: "30px"
components:
  button-primary:
    backgroundColor: "{colors.green}"
    textColor: "{colors.surface}"
    typography: "{typography.button}"
    rounded: "{rounded.button}"
    padding: "9px 16px"
  button-primary-hover:
    backgroundColor: "{colors.green-hover}"
  button-outline:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.button}"
    rounded: "{rounded.button}"
    padding: "9px 16px"
  button-soft:
    backgroundColor: "{colors.wash}"
    textColor: "{colors.green}"
    typography: "{typography.button}"
    rounded: "{rounded.button}"
    padding: "9px 16px"
  button-soft-hover:
    backgroundColor: "{colors.wash-hover}"
  button-link:
    textColor: "{colors.green}"
    typography: "{typography.button}"
    rounded: "{rounded.link}"
    padding: "0px"
  button-icon:
    textColor: "{colors.secondary}"
    size: "36px"
    rounded: "{rounded.circle}"
    padding: "0px"
  button-icon-pressed:
    backgroundColor: "{colors.wash}"
    textColor: "{colors.green}"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.field}"
    padding: "11px 13px"
  navigation:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.navigation}"
    padding: "{spacing.xs}"
  tab-current:
    backgroundColor: "{colors.wash}"
    textColor: "{colors.green}"
    rounded: "{rounded.tab}"
    padding: "7px 16px"
  chip:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.chip}"
    padding: "6px 10px"
  chip-pressed:
    backgroundColor: "{colors.wash}"
    textColor: "{colors.green}"
  panel:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
    padding: "{spacing.panel}"
  search:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.search}"
    padding: "7px 8px 7px 20px"
  search-action:
    backgroundColor: "{colors.green}"
    textColor: "{colors.surface}"
    rounded: "{rounded.action}"
    padding: "12px 22px"
  job-title:
    typography: "{typography.job-title}"
    textColor: "{colors.ink}"
    rounded: "{rounded.link}"
  dialog:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.dialog}"
    padding: "0px"
---

# Design System: JobWatch BD

## Overview

**Creative North Star: "The job board"**

A warm cream background, white panels and green controls give JobWatch BD the calm appearance of the AriseSell reference. The briefcase with a pulse line and the two-tone JobWatch BD wordmark give the board its own identity.

Readers compare several jobs at once. Align the role, employer and deadline across rows so the eye can follow one detail down the list. Keep the bookmark and calendar controls in a separate column so that long Bengali and English titles have room to wrap.

**Key Characteristics:**

- A white navigation pill with a mint current tab.
- One continuous list with fine dividers and clearly aligned actions.
- Variable fonts for Bengali and Latin text, with extra room for descriptions.
- Green actions and restrained shadows over warm neutrals.

## Colors

### Primary

Use green for primary actions, links and match information. Deepen it on hover. Pair green with the mint wash for selected controls, government job icons and supporting actions. The darker mint marks hover on a soft button. A separate green outline marks keyboard focus.

### Secondary

Dark teal anchors the first half of the wordmark. A blue building on pale blue identifies a non-government role. Keep the sector name beside the other job details. Use red text on pale peach for alerts.

### Neutral

The cream canvas separates white panels. Ink carries titles, slate carries descriptions and muted slate carries small print. Use a fine warm line for panels and a slightly darker line for editable fields.

**The Selection Rule.** Pair a selected color with another cue, such as a heavier tab label, a filled bookmark or a check beside the subject.

## Typography

Use Inter Variable for Latin text and Noto Sans Bengali Variable for Bengali glyphs. Set the document language when the reader switches languages. Headers use balanced wrapping. Paragraphs get more leading (1.75) than ordinary interface text (1.6).

- The display heading scales with the viewport. At phone widths it uses a smaller range (24–32px). Admin pages use a fixed heading (32px).
- Section headings introduce results, dialogs and lists. Panel titles and job titles sit close in size, with the job title allowed to wrap independently.
- Labels sit directly above inputs. Keep employer names, deadlines and status details smaller than the role and separate them with spacing.

**The Bengali Heading Rule.** Reset letter spacing to zero on Bengali page, section and panel headings.

## Layout

Center the page at 92% of the viewport up to 1160px. The header is 74px tall on desktop. Center the search controls in a strip up to 820px wide. A flexible list and a 316px sidebar share a 28px gap. Align the first sidebar panel with the list below its heading. Use a 16px gap between panels and between form fields.

The admin console pairs a 180px navigation column with a flexible work area. Let account controls wrap and show the plan forms side by side when space allows.

| Viewport | Adaptation |
| --- | --- |
| Up to 960px | Narrow the sidebar to 260px, reduce panel padding to 16px and stack row actions. Reduce admin navigation to 150px. |
| Up to 815px | Move navigation to a full row. Put sector and preferences below the search input. Stack content and sidebar, wrap admin tabs and put job actions side by side again. |
| Up to 530px | Stack job actions, reduce the sector icon container to 31px and use 15px job titles. Stack admin plan forms and enlarge form inputs to 16px. |

## Elevation & Depth

A subtle shadow separates the header and navigation from their background. The current tab and primary buttons have a faint green shadow. A broader shadow lifts the search controls over a white-to-mint gradient. Dialogs use the deepest shadow and a translucent dark green backdrop.

**The List Rule.** Give a group of job or inbox rows one border. Separate adjacent entries with a fine divider and keep the rows flat.

## Shapes

Use full curves for navigation, search and selectable subjects. Buttons and fields have smaller corners than panels. Circular buttons hold individual actions. The sector icon sits in a rounded square, echoing the briefcase mark. Keep the dialog slightly rounder than a panel.

## Components

### Navigation and search

Place the brand first, followed by the page tabs, language switch and account controls. Apply the current treatment through `aria-current="page"`. Use a shared search border that turns green when a control receives focus. Label the search input and sector selector independently.

### Actions and inputs

Use a solid green button for the main action, white outlined buttons for alternatives and soft mint for profile actions. Text actions underline on hover. Disabled buttons retain their shape at reduced opacity. Keyboard focus uses a green outline (3px) with a matching offset. Subject chips wrap and show a check when pressed.

### Listings, reminders and inbox

Put the sector icon beside the title, employer and metadata. Show grade and location when available. Keep the deadline visible and link to the source in the detail dialog. Use a pale green background for unread entries. Show the reminder time and status together, with Asia/Dhaka visible on the reminders page.

### Panels and dialogs

Use a white panel for profile, reminder and plan settings. Admins edit access and alert limits through form fields. The account view shows the plan and expiry or billing status. Keep prices and checkout out of the interface while billing is off.

Fit dialogs within 95vw and 92dvh, with a width limit of 510px. Leave room for the close button. Dialogs rise gently on opening (10px over 220ms). Disable animations and transitions when the reader requests reduced motion.

## Do's and Don'ts

- **Do** keep long titles readable and let job details wrap.
- **Do** use visible sector labels alongside icons and show reminder status in words.
- **Do** check the full navigation and form layouts in Bengali and English.
- **Don't** apply the tight Latin heading spacing to Bengali headings.
- **Don't** add separate borders or shadows around each listing.
- **Don't** hide the source link or deadline behind a hover interaction.
