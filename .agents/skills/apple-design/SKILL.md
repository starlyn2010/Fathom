---
name: apple-design
description: >-
  Apple Human Interface Guidelines (HIG), macOS Sequoia / iOS typography, continuous curvature (squircles),
  refined materials, frosted vibrancy, and precision tactile microinteractions.
---

# Apple Design Skill (Human Interface Guidelines)

Implementation framework for Apple-level visual craftsmanship, typography, and interaction physics.

## Core Pillars
1. **Typography & Hierarchy**:
   - System font stack: `-apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", system-ui, sans-serif`.
   - Optical tracking: tight letter-spacing for large titles (`-0.02em`), neutral tracking for body text.
   - Contrast levels: Primary text (`#1d1d1f`), Secondary text (`#86868b`), Tertiary caption (`#a1a1a6`).

2. **Materials & Depth**:
   - Subtle frosted glass and translucent surfaces (`backdrop-filter: blur(20px)`, `background: rgba(255, 255, 255, 0.82)`).
   - Refined hair-thin borders (`1px solid rgba(0, 0, 0, 0.08)` in light mode, `1px solid rgba(255, 255, 255, 0.12)` in dark mode).
   - Layered drop shadows with multi-stop ambient diffusion (`0 1px 3px rgba(0,0,0,0.04), 0 8px 24px rgba(0,0,0,0.06)`).

3. **Continuous Curvature (Squircle Radii)**:
   - Smooth curvature for cards (`16px`), inputs (`18px`), and interactive pills (`9999px`).
   - Seamless nested radii (`outer_radius = inner_radius + padding`).

4. **Interaction Physics & Motion**:
   - Apple spring timing curve: `cubic-bezier(0.16, 1, 0.3, 1)`.
   - Subtle scale-down effect on button press (`transform: scale(0.97)`).
   - Smooth accordion transitions with opacity blending.
