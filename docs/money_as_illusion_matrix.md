# Money as an Illusion — Solved with Matrix Multiplication

> A thought experiment: *"Suppose money is just an illusion. How would you solve it
> using matrix multiplication?"*
>
> Short answer: **money is a choice of coordinates, not a thing.** Strip the price
> labels away and what remains is a system of real flows. Solve the flows by
> repeated matrix multiplication (a Neumann series), then read money back off as an
> arbitrary rescaling. The only things that survive the stripping — and therefore the
> only things that are *real* — are the flow operator `(I − A)⁻¹` and the dominant
> eigenvector of `A`.

This document records the reasoning and the numerical evidence. All numbers below
were produced by directly running the loops shown, not asserted.

---

## 1. The core model: real flows, not prices

Model a two-good economy (apples 🍎 and bread 🍞). The crucial fact is that
**making stuff needs stuff**:

|                     | to make 1 apple | to make 1 bread |
| ------------------- | --------------- | --------------- |
| **apples** (input)  | 0.2             | 0.4             |
| **bread**  (input)  | 0.3             | 0.1             |

That grid is the matrix `A`:

```
A = [[0.2, 0.4],
     [0.3, 0.1]]
```

`A[i][j]` = real units of good `i` required to produce one unit of good `j`.

Let `d = [10, 10]` be **final demand** — what consumers actually want. Total real
output `x` must satisfy:

```
x = A·x + d          (output = intermediate use + final demand)
```

Rearranged: `(I − A)·x = d`. The solution is the Neumann series — literally
*repeated matrix multiplication*:

```
x = d + A·d + A²·d + A³·d + …
```

## 2. "Keep multiplying until it settles"

Each round means one thing: **add what it takes to make the previous round.**

One-good warm-up (making 1 loaf burns 0.5 loaf; demand = 10):

```
round | total  | extra added this round
  0   | 10.000 | (just the demand)
  1   | 15.000 | +5.0000
  2   | 17.500 | +2.5000
  3   | 18.750 | +1.2500
  4   | 19.375 | +0.6250
  5   | 19.6875| +0.3125
  ...              extra halves each round ...
 SETTLES at 20.000   (check: 10 + 0.5·20 = 20 ✓)
```

The added amount **halves** every round because the feedback multiplier is `0.5 < 1`.
Each correction is a fraction of the last, so it shrinks toward zero — and when the
correction is ~0, adding it changes nothing. That is "settled." It is exactly a ball
bouncing to half its height each time: big bounces, then smaller, then rest.

Two-good economy, same loop applied to both goods at once:

```
round | apples  | bread   | moved this round
  0   |  10.000 |  10.000 | apples +10.000, bread +10.000
  1   |  16.000 |  14.000 | apples  +6.000, bread  +4.000
  2   |  18.800 |  16.200 | apples  +2.800, bread  +2.200
  3   |  20.240 |  17.260 | apples  +1.440, bread  +1.060
  4   |  20.952 |  17.798 | apples  +0.712, bread  +0.538
  5   |  21.310 |  18.065 | apples  +0.358, bread  +0.267
  6   |  21.488 |  18.199 | apples  +0.178, bread  +0.134
  7   |  21.577 |  18.266 | apples  +0.089, bread  +0.067
  8   |  21.622 |  18.300 | apples  +0.045, bread  +0.033
 SETTLES at apples = 21.667, bread = 18.333
```

Residual `‖(I − A)x − d‖ ≈ 5.7e-14` — exact to numerical precision.

> **The rule in one sentence:** each round, add what it takes to make the last round;
> because each thing costs *less than one of itself*, every added bit is smaller than
> the last, so the numbers creep toward a value that finally stops changing — the answer.

## 3. The value operator: the Leontief inverse

The same repeated multiplication builds the operator that maps **demand → required
production**, the Leontief inverse `(I − A)⁻¹ = I + A + A² + …`:

```
1.4265  0.6765  0.3971
0.3676  1.6176  0.5147
0.3088  0.5588  1.6324
```

Column `j` = real output every sector must make per extra unit of final demand for
good `j`. This is the *real* content of "value": it turns wants into work.

## 4. Where money enters — and why it is an illusion

Money shows up **only at the end**, as a price vector `p` glued on top. Every
nominal quantity is a dot product `p · x`. Re-denominate the currency and watch:

```
p      = 1, 2, 1.5          -> nominal value = 164.37   (3-sector example)
p·1e3  = 1000, 2000, 1500   -> nominal value = 164375.00
real x = 36.10, 31.99, 42.87   (unchanged)
```

2-good version:

```
p = [1, 2]    -> total = 58.33
p = [10, 20]  -> total = 583.33     (×100, real goods unchanged)
```

**Every money number scaled; reality did not move.** Money is a coordinate label.
Renaming the unit inflates the number but leaves the apples and bread alone. That is
what "money is an illusion" means, stated as linear algebra: **nominal value is not
gauge-invariant.**

What *is* invariant is the direction — the dominant eigenvector of `A` (relative real
values), found by power iteration (again, repeated matrix multiplication):

```
v(A)     = 0.5774, 0.5774, 0.5774
v(999·A) = 0.5774, 0.5774, 0.5774   -> identical direction
```

The direction survives any rescaling of the economy or the currency. The scale does
not. **Keep the direction; discard the scale.**

## 5. The catch: this "settles" only when the matrix is frozen and g < 1

The simple model above quietly assumes:

1. the recipe matrix `A` **never changes**, and
2. each good costs **less than one of itself** (`g < 1`).

A tech startup breaks **both**. Same loop, only the feedback number `g` changes:

```
g=0.5  -> 10, 15, 18, 19, 19 … -> 20     SETTLES   (a factory / commodity)
g=1.0  -> 10, 20, 30, 40, 50 … -> 300    LINEAR    (a services firm)
g=1.15 -> 10, 22, 35, 50, 67 … -> 4347   EXPLODES  (a startup: hockey stick)
```

- `g < 1` → corrections shrink → settles (old economy).
- `g = 1` → corrections stay constant → linear, never settles.
- `g > 1` → corrections grow → **bolts off the chart** (network effects / zero
  marginal cost: each user brings more than one more user).

So "keep multiplying until it settles" is only true for `g < 1`. A startup is
precisely the case where it **doesn't** settle — same matrix multiplication, opposite
destination. Not different math; a different eigenvalue.

### The upgrade that makes the model fit

Don't freeze the matrix. Let it depend on scale and on time (learning):

```
x_{t+1} = A(x_t, t) · x_t + d
```

Each step is still the same multiply-and-add. What changed is that `A` is now a
**function, not a constant**:

- **Scale** → marginal cost falls toward 0 (software) → self-friction shrinks → growth accelerates.
- **Time** → you learn; the recipe is rewritten by data (better targeting, better PMF).
- **Saturation** → eventually `g` falls back below 1 and it settles again ("the market matured").

A startup's life is this knob moving: `g < 1` (searching) → crosses 1 (PMF / network
effect) → runs hot `g > 1` (hockey stick) → falls back `g < 1` (mature company).

## 6. Startup valuation is where the illusion peaks

A startup's value today is a *discounted sum of a future that doesn't exist yet*:

```
value = profit₀ + (g/γ)·profit₀ + (g/γ)²·profit₀ + …  =  profit₀ / (1 − g/γ)
```

with `g` = growth and `γ` = discount rate:

```
g=0.9,  γ=1.20 -> value = 4.00          (settles — priceable normal business)
g=1.10, γ=1.20 -> value = 12.00         (still settles)
g=1.25, γ=1.20 -> value = INFINITY      (growth beats the discount -> never settles)
```

When growth beats the discount, the sum **never settles** — there is *no computable
answer*. So the "valuation" is whatever story founder and investor agree on. That is
money-as-illusion at maximum strength: **a divergent series dressed up as a number.**

## 7. Why this maps onto OpenOutreach

The repo is the same shape, with people instead of goods:

| Illusion model            | OpenOutreach analogue                                             |
| ------------------------- | ---------------------------------------------------------------- |
| states/flow matrix `A`    | deal-state transitions (`QUALIFIED → … → COMPLETED`)              |
| `x = A·x + d` over time   | scheduler slot planning (`plan_*_window`, `1 immediate + n−1`)    |
| value operator `(I−A)⁻¹`  | GP/BALD qualifier: maps "closed customer" → required prospecting  |
| nominal `p · x`           | revenue — the label, not the system                               |
| live `A(x,t)`             | the qualifier **re-estimates its model from every outcome**       |

The qualifier in `linkedin/ml/qualifier.py` is deliberately **not** a frozen Leontief
table: it rewrites its own model from each label and toggles between *exploit*
(harvest the known recipe, `g>1` mode) and *explore* (go learn a better recipe). A
startup's `A(x,t)` and this updating qualifier are the same move:

> **The matrix that solves the problem is one you keep re-estimating.**

## 8. The takeaway

- Money is a coordinate; real value is the invariant direction. Scale is fiction.
- Solve the system by **repeated matrix multiplication** (`x ← d + A·x`), i.e. the
  Neumann series / Leontief inverse — no prices, no currency required.
- It "settles" only when the weird knob `g < 1`. For a startup `g > 1`, it doesn't
  settle — and for valuation when growth beats the discount, the money answer is
  **undefined**, which is the illusion at its peak.

## 9. Implemented in this repo

The model is wired into OpenOutreach for a real service funnel:

- **Data**: `crm.DealStateTransition` (append-only state-change log — the transition
  matrix source), `Deal.value` / `Deal.cost_to_deliver` (the price vector `p`),
  `Deal.is_referral` (the growth knob `g`), `ActionLog.effort_seconds` (cost `A`).
- **Math**: `linkedin/pipeline/funnel.py` — `transition_counts`, `conversion_rates`,
  `inverse_funnel`, `bottleneck_ranking`, `weakest_link` (pure, unit-tested).
- **Command**: `python manage.py pipeline_matrix [--campaign NAME] [--target N]` —
  prints the transition matrix, the inverse funnel (per `N` completions), the
  bottleneck ranking + weakest link, and cost per win + deal value.

Tested in `tests/test_pipeline_matrix.py`.
