-- Copyright 2026 Zuhal Karadavut
-- SPDX-License-Identifier: Apache-2.0

/-
# Kleene Three-Valued Logic and Core SQL Operators

Constructive Lean 4 formalization of Kleene strong three-valued logic (`TRUE`, `FALSE`, `UNKNOWN`)
and nullable SQL expression and relation operators used to check SQL rewrite soundness.
-/
namespace SqlScorecard

/-- SQL three-valued truth type: `t` (TRUE), `f` (FALSE), `u` (UNKNOWN). -/
inductive SQLBool where
  | t : SQLBool
  | f : SQLBool
  | u : SQLBool
  deriving DecidableEq, Repr

/-- Kleene three-valued negation (`NOT`). -/
def kNot : SQLBool → SQLBool
  | .t => .f
  | .f => .t
  | .u => .u

/-- Kleene strong three-valued conjunction (`AND`). -/
def kAnd : SQLBool → SQLBool → SQLBool
  | .f, _  => .f
  | _,  .f => .f
  | .t, .t => .t
  | _,  _  => .u

/-- Kleene strong three-valued disjunction (`OR`). -/
def kOr : SQLBool → SQLBool → SQLBool
  | .t, _  => .t
  | _,  .t => .t
  | .f, .f => .f
  | _,  _  => .u

/-- SQL `WHERE` clause filtering semantics: only `TRUE` passes; `FALSE` and `UNKNOWN` are dropped. -/
def whereAccepts : SQLBool → Bool
  | .t => true
  | .f => false
  | .u => false

/-- Constructive integer equality returning `Bool`, built directly on `Int.decEq`. -/
def intEqBool (a b : Int) : Bool :=
  match Int.decEq a b with
  | isTrue _  => true
  | isFalse _ => false

theorem intEqBool_refl (a : Int) : intEqBool a a = true := by
  unfold intEqBool
  cases h : Int.decEq a a with
  | isTrue _ => rfl
  | isFalse hne => exact False.elim (hne rfl)

/-- Nullable equality (`x = y`). Returns `UNKNOWN` if either operand is `NULL` (`none`). -/
def sqlEq : Option Int → Option Int → SQLBool
  | some a, some b => if intEqBool a b then .t else .f
  | _,      _      => .u

/-- Nullable inequality (`x <> y`). Returns `UNKNOWN` if either operand is `NULL` (`none`). -/
def sqlNeq : Option Int → Option Int → SQLBool
  | some a, some b => if intEqBool a b then .f else .t
  | _,      _      => .u

/-- SQL `x IS NOT NULL`. Never `UNKNOWN`. -/
def sqlIsNotNull : Option Int → SQLBool
  | some _ => .t
  | none   => .f

/-- Nullable strict less-than (`x < y`). -/
def sqlLt : Option Int → Option Int → SQLBool
  | some a, some b => if a < b then .t else .f
  | _,      _      => .u

/-- Nullable less-than-or-equal (`x <= y`). -/
def sqlLe : Option Int → Option Int → SQLBool
  | some a, some b => if a <= b then .t else .f
  | _,      _      => .u

/-- Nullable strict greater-than (`x > y`). -/
def sqlGt : Option Int → Option Int → SQLBool
  | some a, some b => if b < a then .t else .f
  | _,      _      => .u

/-- Nullable greater-than-or-equal (`x >= y`). -/
def sqlGe : Option Int → Option Int → SQLBool
  | some a, some b => if b <= a then .t else .f
  | _,      _      => .u

/-- Nullable SQL `BETWEEN` (`x BETWEEN a AND b`), defined as `x >= a AND x <= b`. -/
def sqlBetween (x a b : Option Int) : SQLBool :=
  kAnd (sqlGe x a) (sqlLe x b)

/-- Nullable SQL `IN` membership (`x IN (y1, ..., yn)`). -/
def sqlIn (x : Option Int) : List (Option Int) → SQLBool
  | []      => .f
  | y :: ys => kOr (sqlEq x y) (sqlIn x ys)

/-- Nullable SQL `NOT IN` membership (`x NOT IN (y1, ..., yn)`), defined as `NOT (x IN (...))`. -/
def sqlNotIn (x : Option Int) (ys : List (Option Int)) : SQLBool :=
  kNot (sqlIn x ys)

/-- SQL correlated `NOT EXISTS (SELECT 1 FROM R WHERE R.val = x)`.
Always two-valued: returns `FALSE` if any row in `ys` passes `WHERE R.val = x`, else `TRUE`. -/
def sqlNotExists (x : Option Int) (ys : List (Option Int)) : SQLBool :=
  if ys.any (fun y => whereAccepts (sqlEq x y)) then .f else .t

/-- SQL `COUNT(*)` over a table column slice (counts all rows including `NULL`). -/
def sqlCountStar (rows : List (Option Int)) : Nat :=
  rows.length

/-- SQL `COUNT(col)` over a table column slice (counts only non-`NULL` rows). -/
def sqlCountCol (rows : List (Option Int)) : Nat :=
  (rows.filter Option.isSome).length

/-- SQL `COALESCE(a, b)` returning `a` if non-`NULL`, otherwise `b`. -/
def sqlCoalesce : Option Int → Option Int → Option Int
  | some a, _ => some a
  | none,   b => b

/-- Nullable SQL addition (`a + b`). Propagates `NULL` if either operand is `NULL`. -/
def sqlAdd : Option Int → Option Int → Option Int
  | some a, some b => some (a + b)
  | _,      _      => none

/-- Left-table row for `LEFT JOIN` modeling. -/
structure LeftRow where
  id  : Int
  key : Int
  deriving DecidableEq, Repr

/-- Right-table row for `LEFT JOIN` modeling, with a nullable payload column `val`. -/
structure RightRow where
  key : Int
  val : Option Int
  deriving DecidableEq, Repr

/-- Output row of a `LEFT JOIN`: the left row paired with `some r` on match or `none` when unmatched. -/
abbrev JoinedRow := LeftRow × Option RightRow

/-- SQL `LEFT OUTER JOIN` preserving every unmatched left row as `(l, none)`. -/
def sqlLeftJoin (left : List LeftRow) (right : List RightRow)
    (onCond : LeftRow → RightRow → SQLBool) : List JoinedRow :=
  left.flatMap fun l =>
    let matched := right.filter (fun r => whereAccepts (onCond l r))
    if matched.isEmpty then
      [(l, none)]
    else
      matched.map (fun r => (l, some r))

/- ## Core Kleene Three-Valued Algebraic Lemmas -/

theorem kNot_kNot (a : SQLBool) : kNot (kNot a) = a := by
  cases a <;> rfl

theorem kNot_kAnd (a b : SQLBool) : kNot (kAnd a b) = kOr (kNot a) (kNot b) := by
  cases a <;> cases b <;> rfl

theorem kNot_kOr (a b : SQLBool) : kNot (kOr a b) = kAnd (kNot a) (kNot b) := by
  cases a <;> cases b <;> rfl

theorem kAnd_comm (a b : SQLBool) : kAnd a b = kAnd b a := by
  cases a <;> cases b <;> rfl

theorem kOr_comm (a b : SQLBool) : kOr a b = kOr b a := by
  cases a <;> cases b <;> rfl

theorem kOr_false (a : SQLBool) : kOr a .f = a := by
  cases a <;> rfl

theorem whereAccepts_kOr (a b : SQLBool) :
    whereAccepts (kOr a b) = (whereAccepts a || whereAccepts b) := by
  cases a <;> cases b <;> rfl

theorem whereAccepts_kAnd (a b : SQLBool) :
    whereAccepts (kAnd a b) = (whereAccepts a && whereAccepts b) := by
  cases a <;> cases b <;> rfl

theorem kNot_sqlLt (x y : Option Int) : kNot (sqlLt x y) = sqlGe x y := by
  cases x with
  | none =>
    cases y <;> rfl
  | some a =>
    cases y with
    | none => rfl
    | some b =>
      simp only [sqlLt, sqlGe]
      by_cases h : a < b
      · have hle : ¬ (b ≤ a) := Int.not_le.mpr h
        simp [h, hle, kNot]
      · have hle : b ≤ a := Int.not_lt.mp h
        simp [h, hle, kNot]

theorem kNot_sqlGt (x y : Option Int) : kNot (sqlGt x y) = sqlLe x y := by
  cases x with
  | none =>
    cases y <;> rfl
  | some a =>
    cases y with
    | none => rfl
    | some b =>
      simp only [sqlGt, sqlLe]
      by_cases h : b < a
      · have hle : ¬ (a ≤ b) := Int.not_le.mpr h
        simp [h, hle, kNot]
      · have hle : a ≤ b := Int.not_lt.mp h
        simp [h, hle, kNot]

end SqlScorecard
