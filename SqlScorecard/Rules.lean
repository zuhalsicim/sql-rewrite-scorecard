-- Copyright 2026 Zuhal Karadavut
-- SPDX-License-Identifier: Apache-2.0

import SqlScorecard.ThreeValued

/-
# 10-Rule SQL Rewrite Soundness Scorecard

Machine-checked soundness proofs and counterexamples for 10 SQL rewrite rules
under Kleene three-valued logic, nullable columns, and outer joins.
-/
namespace SqlScorecard

/- ## Rule 1: `NOT IN` to `NOT EXISTS` -/

def sqlFilterNotIn (xs ys : List (Option Int)) : List (Option Int) :=
  xs.filter (fun x => whereAccepts (sqlNotIn x ys))

def sqlFilterNotExists (xs ys : List (Option Int)) : List (Option Int) :=
  xs.filter (fun x => whereAccepts (sqlNotExists x ys))

theorem rule01_counterexample_not_in :
    sqlFilterNotIn [some 1, some 2, some 3] [some 2, none] = [] := rfl

theorem rule01_counterexample_not_exists :
    sqlFilterNotExists [some 1, some 2, some 3] [some 2, none] = [some 1, some 3] := rfl

/-- Rule 1 fails when the subquery contains `NULL`: `NOT IN` drops every row,
while `NOT EXISTS` keeps rows `1` and `3`. -/
theorem rule01_unsound_nullable :
    sqlFilterNotIn [some 1, some 2, some 3] [some 2, none] ≠
    sqlFilterNotExists [some 1, some 2, some 3] [some 2, none] := by
  decide

/-- Rule 1 also fails when the subquery is `NOT NULL` if the outer column contains `NULL`:
`NULL NOT IN (2)` evaluates to `UNKNOWN` (dropped), while `NOT EXISTS` evaluates to `TRUE` (kept). -/
theorem rule01_unsound_outer_null :
    sqlFilterNotIn [none] [some 2] ≠ sqlFilterNotExists [none] [some 2] := by
  decide

private theorem kOr_bool_ite (a b : Bool) :
    kOr (if a then .t else .f) (if b then .t else .f) = if (a || b) then .t else .f := by
  cases a <;> cases b <;> rfl

private theorem sqlIn_some_map_some (v : Int) (ys : List Int) :
    sqlIn (some v) (ys.map some) = if ys.any (fun z => intEqBool v z) then .t else .f := by
  induction ys with
  | nil => rfl
  | cons y ys ih =>
    simp only [List.map, sqlIn, sqlEq, List.any, ih]
    exact kOr_bool_ite (intEqBool v y) (ys.any (fun z => intEqBool v z))

private theorem any_whereAccepts_sqlEq_some (v : Int) (ys : List Int) :
    (ys.map some).any (fun z => whereAccepts (sqlEq (some v) z)) = ys.any (fun z => intEqBool v z) := by
  induction ys with
  | nil => rfl
  | cons y ys ih =>
    simp only [List.map, List.any]
    rw [ih]
    simp only [sqlEq]
    cases (intEqBool v y) <;> rfl

theorem rule01_pred_sound_not_null (v : Int) (ys : List Int) :
    sqlNotIn (some v) (ys.map some) = sqlNotExists (some v) (ys.map some) := by
  simp only [sqlNotIn, sqlNotExists, sqlIn_some_map_some, any_whereAccepts_sqlEq_some]
  cases (ys.any (fun z => intEqBool v z)) <;> rfl

/-- Rule 1 is universally sound when both the outer column and the subquery column are `NOT NULL`. -/
theorem rule01_sound_not_null (xs ys : List Int) :
    sqlFilterNotIn (xs.map some) (ys.map some) = sqlFilterNotExists (xs.map some) (ys.map some) := by
  induction xs with
  | nil => rfl
  | cons x xs ih =>
    simp only [sqlFilterNotIn, sqlFilterNotExists, List.map, List.filter]
    rw [rule01_pred_sound_not_null x ys]
    cases (whereAccepts (sqlNotExists (some x) (ys.map some)))
    · exact ih
    · exact congrArg (List.cons (some x)) ih


/-- Rule 1 with a guard: `NOT (x IN (...) AND x IS NOT NULL)`. -/
def sqlNotInGuarded (x : Option Int) (ys : List (Option Int)) : SQLBool :=
  kNot (kAnd (sqlIn x ys) (sqlIsNotNull x))

def sqlFilterNotInGuarded (xs ys : List (Option Int)) : List (Option Int) :=
  xs.filter (fun x => whereAccepts (sqlNotInGuarded x ys))

/-- The guard does not help when the subquery contains `NULL`: rows `1` and `3` are still lost. -/
theorem rule01_unsound_guarded_nullable :
    sqlFilterNotInGuarded [some 1, some 2, some 3, none] [some 2, none] ≠
    sqlFilterNotExists [some 1, some 2, some 3, none] [some 2, none] := by
  decide

private theorem sqlNotExists_none (ys : List (Option Int)) : sqlNotExists none ys = .t := by
  have h : ys.any (fun y => whereAccepts (sqlEq none y)) = false := by
    induction ys with
    | nil => rfl
    | cons y ys ih => exact ih
  simp only [sqlNotExists, h]
  rfl

theorem rule01_pred_sound_guarded (x : Option Int) (ys : List Int) :
    sqlNotInGuarded x (ys.map some) = sqlNotExists x (ys.map some) := by
  cases x with
  | none =>
    rw [sqlNotExists_none]
    simp only [sqlNotInGuarded, sqlIsNotNull]
    cases (sqlIn none (ys.map some)) <;> rfl
  | some v =>
    rw [← rule01_pred_sound_not_null v ys]
    simp only [sqlNotInGuarded, sqlNotIn, sqlIsNotNull]
    cases (sqlIn (some v) (ys.map some)) <;> rfl

/-- With the guard, Rule 1 is sound when the subquery column is `NOT NULL`, even if `x` is `NULL`. -/
theorem rule01_sound_guarded (xs : List (Option Int)) (ys : List Int) :
    sqlFilterNotInGuarded xs (ys.map some) = sqlFilterNotExists xs (ys.map some) := by
  induction xs with
  | nil => rfl
  | cons x xs ih =>
    simp only [sqlFilterNotInGuarded, sqlFilterNotExists, List.filter]
    rw [rule01_pred_sound_guarded x ys]
    cases (whereAccepts (sqlNotExists x (ys.map some)))
    · exact ih
    · exact congrArg (List.cons x) ih


/- ## Rule 2: `COUNT(*)` to `COUNT(col)` -/

theorem rule02_counterexample_star :
    sqlCountStar [some 1, none, some 3] = 3 := rfl

theorem rule02_counterexample_col :
    sqlCountCol [some 1, none, some 3] = 2 := rfl

/-- Rule 2 fails on nullable columns: `COUNT(*)` counts all 3 rows, `COUNT(col)` counts only 2. -/
theorem rule02_unsound_nullable :
    sqlCountStar [some 1, none, some 3] ≠ sqlCountCol [some 1, none, some 3] := by
  decide

/-- Rule 2 is universally sound when the column has a `NOT NULL` constraint. -/
theorem rule02_sound_not_null (rows : List Int) :
    sqlCountStar (rows.map some) = sqlCountCol (rows.map some) := by
  induction rows with
  | nil => rfl
  | cons r rs ih =>
    simp only [sqlCountStar, sqlCountCol, List.map, List.filter, Option.isSome, List.length]
    exact congrArg Nat.succ ih


/- ## Rule 3: `x <> c` to `NOT (x = c)` -/

/-- Rule 3 is universally sound in full Kleene three-valued logic, including `NULL` operands. -/
theorem rule03_sound_always (x c : Option Int) :
    sqlNeq x c = kNot (sqlEq x c) := by
  cases x with
  | none =>
    cases c <;> rfl
  | some a =>
    cases c with
    | none => rfl
    | some b =>
      simp only [sqlNeq, sqlEq]
      cases (intEqBool a b) <;> rfl

theorem rule03_sound_where (x c : Option Int) :
    whereAccepts (sqlNeq x c) = whereAccepts (kNot (sqlEq x c)) := by
  rw [rule03_sound_always]


/- ## Rule 4: `x = c OR x <> c` to `TRUE` (tautology elimination) -/

/-- Rule 4 fails on nullable operands: `NULL = 5 OR NULL <> 5` evaluates to `UNKNOWN`,
which `WHERE` drops, whereas `TRUE` keeps the row. -/
theorem rule04_unsound_nullable :
    whereAccepts (kOr (sqlEq none (some 5)) (sqlNeq none (some 5))) ≠ whereAccepts .t := by
  decide

/-- Rule 4 is universally sound when both `x` and `c` are `NOT NULL`. -/
theorem rule04_sound_not_null (x c : Int) :
    kOr (sqlEq (some x) (some c)) (sqlNeq (some x) (some c)) = .t := by
  simp only [sqlEq, sqlNeq]
  cases (intEqBool x c) <;> rfl

theorem rule04_sound_not_null_where (x c : Int) :
    whereAccepts (kOr (sqlEq (some x) (some c)) (sqlNeq (some x) (some c))) = whereAccepts .t := by
  rw [rule04_sound_not_null]


/- ## Rule 5: `LEFT JOIN ... WHERE r.val = c` to `LEFT JOIN ... ON ... AND r.val = c` -/

def whereRightEq (c : Int) : JoinedRow → Bool
  | (_, some r) => whereAccepts (sqlEq r.val (some c))
  | (_, none)   => whereAccepts (sqlEq none (some c))

def leftJoinWhere (left : List LeftRow) (right : List RightRow) (c : Int) : List JoinedRow :=
  (sqlLeftJoin left right (fun l r => sqlEq (some l.key) (some r.key))).filter (whereRightEq c)

def leftJoinPushdown (left : List LeftRow) (right : List RightRow) (c : Int) : List JoinedRow :=
  sqlLeftJoin left right (fun l r =>
    kAnd (sqlEq (some l.key) (some r.key)) (sqlEq r.val (some c)))

def rule05Left : List LeftRow :=
  [{ id := 1, key := 10 }, { id := 2, key := 20 }]

def rule05Right : List RightRow :=
  [{ key := 10, val := some 99 }]

theorem rule05_counterexample_where :
    leftJoinWhere rule05Left rule05Right 99 =
      [({ id := 1, key := 10 }, some { key := 10, val := some 99 })] := rfl

theorem rule05_counterexample_pushdown :
    leftJoinPushdown rule05Left rule05Right 99 =
      [({ id := 1, key := 10 }, some { key := 10, val := some 99 }),
       ({ id := 2, key := 20 }, none)] := rfl

/-- Rule 5 fails for outer joins: filtering `r.val = c` in `WHERE` removes unmatched `NULL`-padded
left rows (turning the outer join into an inner join), whereas pushing `r.val = c` into `ON`
preserves unmatched left rows as `(l, none)`. -/
theorem rule05_unsound_outer_join :
    leftJoinWhere rule05Left rule05Right 99 ≠ leftJoinPushdown rule05Left rule05Right 99 := by
  decide

private theorem filter_map_some_eq (l : LeftRow) (right : List RightRow) (c : Int) :
    ((right.filter (fun r => whereAccepts (sqlEq (some l.key) (some r.key)))).map
      (fun r => (l, some r))).filter (whereRightEq c) =
    (right.filter (fun r =>
      whereAccepts (kAnd (sqlEq (some l.key) (some r.key)) (sqlEq r.val (some c))))).map
      (fun r => (l, some r)) := by
  induction right with
  | nil => rfl
  | cons r rs ih =>
    simp only [List.filter]
    rw [whereAccepts_kAnd (sqlEq (some l.key) (some r.key)) (sqlEq r.val (some c))]
    cases (whereAccepts (sqlEq (some l.key) (some r.key)))
    · simp only [Bool.false_and]
      exact ih
    · simp only [Bool.true_and, List.map, List.filter, whereRightEq]
      cases (whereAccepts (sqlEq r.val (some c)))
      · exact ih
      · exact congrArg (List.cons (l, some r)) ih

private theorem filter_isEmpty_false_of_mem {α : Type} {p : α → Bool} {xs : List α} {x : α}
    (hx : x ∈ xs) (hp : p x = true) : (xs.filter p).isEmpty = false := by
  induction xs with
  | nil => cases hx
  | cons y ys ih =>
    simp only [List.filter]
    cases hy : p y
    · cases hx with
      | head =>
        rw [hp] at hy
        cases hy
      | tail _ hmem =>
        exact ih hmem
    · rfl

private theorem list_filter_append {α : Type} (p : α → Bool) (xs ys : List α) :
    (xs ++ ys).filter p = xs.filter p ++ ys.filter p := by
  induction xs with
  | nil => rfl
  | cons x xs ih =>
    simp only [List.cons_append, List.filter]
    cases p x
    · exact ih
    · exact congrArg (List.cons x) ih

/-- Rule 5 holds only when every left row has at least one right row matching both the join key
and the pushed filter predicate (so no unmatched left row ever occurs). -/
theorem rule05_sound_when_total (left : List LeftRow) (right : List RightRow) (c : Int)
    (htotal : ∀ l ∈ left, ∃ r ∈ right, l.key = r.key ∧ r.val = some c) :
    leftJoinWhere left right c = leftJoinPushdown left right c := by
  induction left with
  | nil => rfl
  | cons l ls ih =>
    have hhead : ∃ r ∈ right, l.key = r.key ∧ r.val = some c :=
      htotal l (List.Mem.head ls)
    have htail : ∀ l' ∈ ls, ∃ r ∈ right, l'.key = r.key ∧ r.val = some c :=
      fun l' hm => htotal l' (List.Mem.tail l hm)
    rcases hhead with ⟨r, hrMem, hkey, hval⟩
    have hEqKey : whereAccepts (sqlEq (some l.key) (some r.key)) = true := by
      rw [hkey]
      simp [sqlEq, intEqBool_refl, whereAccepts]
    have hEqVal : whereAccepts (sqlEq r.val (some c)) = true := by
      rw [hval]
      simp [sqlEq, intEqBool_refl, whereAccepts]
    have hBoth : whereAccepts (kAnd (sqlEq (some l.key) (some r.key)) (sqlEq r.val (some c))) = true := by
      rw [whereAccepts_kAnd, hEqKey, hEqVal]
      rfl
    have hNonEmpty1 : (right.filter (fun r => whereAccepts (sqlEq (some l.key) (some r.key)))).isEmpty = false :=
      filter_isEmpty_false_of_mem hrMem hEqKey
    have hNonEmpty2 : (right.filter (fun r =>
        whereAccepts (kAnd (sqlEq (some l.key) (some r.key)) (sqlEq r.val (some c))))).isEmpty = false :=
      filter_isEmpty_false_of_mem hrMem hBoth
    simp only [leftJoinWhere, leftJoinPushdown, sqlLeftJoin, List.flatMap_cons]
    rw [list_filter_append, hNonEmpty1, hNonEmpty2]
    simp only [Bool.false_eq_true, ↓reduceIte]
    rw [filter_map_some_eq l right c]
    have hrec := ih htail
    simp only [leftJoinWhere, leftJoinPushdown, sqlLeftJoin] at hrec
    exact congrArg (List.append _) hrec


/- ## Rule 6: `WHERE x IN (a, NULL)` to `WHERE x = a` -/

private theorem sqlEq_none (x : Option Int) : sqlEq x none = .u := by
  cases x <;> rfl

/-- Rule 6 is universally sound inside a positive `WHERE` clause:
`TRUE OR UNKNOWN = TRUE` and `FALSE OR UNKNOWN = UNKNOWN` (dropped by `WHERE`),
so `WHERE x IN (a, NULL)` accepts the exact same rows as `WHERE x = a`. -/
theorem rule06_sound_in_where (x a : Option Int) :
    whereAccepts (sqlIn x [a, none]) = whereAccepts (sqlEq x a) := by
  simp only [sqlIn, sqlEq_none]
  cases (sqlEq x a) <;> rfl

/-- Rule 6 is NOT sound as a general three-valued expression (outside `WHERE`):
`1 IN (2, NULL)` evaluates to `UNKNOWN`, whereas `1 = 2` evaluates to `FALSE`.
This distinction causes Rule 7 to fail once wrapped in `NOT`. -/
theorem rule06_unsound_as_3vl :
    sqlIn (some 1) [some 2, none] ≠ sqlEq (some 1) (some 2) := by
  decide


/- ## Rule 7: `WHERE x NOT IN (a, NULL)` to `WHERE x <> a` -/

/-- Under `WHERE`, `x NOT IN (a, NULL)` drops every single row for all `x` and `a`. -/
theorem rule07_not_in_with_null_always_false (x a : Option Int) :
    whereAccepts (sqlNotIn x [a, none]) = false := by
  simp only [sqlNotIn, sqlIn, sqlEq_none]
  cases (sqlEq x a) <;> rfl

/-- Rule 7 fails even when `x` and `a` are non-`NULL`: `1 NOT IN (2, NULL)` is dropped
(`UNKNOWN`), while `1 <> 2` is kept (`TRUE`). -/
theorem rule07_unsound_nullable :
    whereAccepts (sqlNotIn (some 1) [some 2, none]) ≠
    whereAccepts (sqlNeq (some 1) (some 2)) := by
  decide

/-- Removing `NULL` from the `NOT IN` list restores exact three-valued equivalence with `x <> a`. -/
theorem rule07_sound_without_null (x a : Option Int) :
    sqlNotIn x [a] = sqlNeq x a := by
  simp only [sqlNotIn, sqlIn, kOr_false]
  exact (rule03_sound_always x a).symm


/- ## Rule 8: `x BETWEEN a AND b` to `NOT (x < a OR x > b)` (De Morgan) -/

/-- Rule 8 is universally sound in full Kleene three-valued logic for all `Option Int`,
including any combination of `NULL` bounds or `NULL` subject. -/
theorem rule08_sound_always (x a b : Option Int) :
    sqlBetween x a b = kNot (kOr (sqlLt x a) (sqlGt x b)) := by
  rw [kNot_kOr, kNot_sqlLt, kNot_sqlGt]
  rfl

theorem rule08_sound_where (x a b : Option Int) :
    whereAccepts (sqlBetween x a b) =
    whereAccepts (kNot (kOr (sqlLt x a) (sqlGt x b))) := by
  rw [rule08_sound_always]


/- ## Rule 9: `COALESCE(x, 0) + y` to `COALESCE(x + y, 0)` -/

theorem rule09_counterexample_lhs :
    sqlAdd (sqlCoalesce none (some 0)) (some 3) = some 3 := rfl

theorem rule09_counterexample_rhs :
    sqlCoalesce (sqlAdd none (some 3)) (some 0) = some 0 := rfl

/-- Rule 9 fails when `x` is `NULL` and `y` is non-`NULL`: `COALESCE(NULL, 0) + 3 = 3`,
whereas `COALESCE(NULL + 3, 0) = 0`. -/
theorem rule09_unsound_nullable :
    sqlAdd (sqlCoalesce none (some 0)) (some 3) ≠
    sqlCoalesce (sqlAdd none (some 3)) (some 0) := by
  decide

/-- Rule 9 also fails when `x` is non-`NULL` and `y` is `NULL`:
`COALESCE(5, 0) + NULL = NULL`, whereas `COALESCE(5 + NULL, 0) = 0`. -/
theorem rule09_unsound_second_null :
    sqlAdd (sqlCoalesce (some 5) (some 0)) none ≠
    sqlCoalesce (sqlAdd (some 5) none) (some 0) := by
  decide

/-- Rule 9 is universally sound when both `x` and `y` are `NOT NULL`. -/
theorem rule09_sound_not_null (x y : Int) :
    sqlAdd (sqlCoalesce (some x) (some 0)) (some y) =
    sqlCoalesce (sqlAdd (some x) (some y)) (some 0) := rfl


/- ## Rule 10: `WHERE x = x` to `WHERE TRUE` (reflexivity elimination) -/

/-- Rule 10 fails on nullable columns: `NULL = NULL` evaluates to `UNKNOWN` (dropped by `WHERE`),
whereas `TRUE` keeps the row. -/
theorem rule10_unsound_nullable :
    whereAccepts (sqlEq none none) ≠ whereAccepts .t := by
  decide

/-- Rule 10 is universally sound when `x` has a `NOT NULL` constraint. -/
theorem rule10_sound_not_null (x : Int) :
    sqlEq (some x) (some x) = .t := by
  simp [sqlEq, intEqBool_refl]

theorem rule10_sound_not_null_where (x : Int) :
    whereAccepts (sqlEq (some x) (some x)) = whereAccepts .t := by
  rw [rule10_sound_not_null]


/- ## Rule 11: `EXCEPT` / `INTERSECT` to `DISTINCT` + `NOT EXISTS` / `EXISTS` -/

/-- Constructive `Option Int` equality where `NULL` (`none`) equals `NULL` (`none`), matching SQL set ops. -/
def optIntEqBool : Option Int → Option Int → Bool
  | none,   none   => true
  | some a, some b => intEqBool a b
  | _,      _      => false

private theorem optIntEqBool_true_iff (a b : Option Int) :
    optIntEqBool a b = true → a = b := by
  cases a with
  | none =>
    cases b with
    | none => intro _; rfl
    | some _ => intro h; cases h
  | some x =>
    cases b with
    | none => intro h; cases h
    | some y =>
      intro h
      simp only [optIntEqBool, intEqBool] at h
      cases hd : Int.decEq x y with
      | isTrue heq => rw [heq]
      | isFalse _ => simp [hd] at h

/-- SQL correlated `EXISTS (SELECT 1 FROM S WHERE S.y = x)`. -/
def sqlExists (x : Option Int) (ys : List (Option Int)) : SQLBool :=
  if ys.any (fun y => whereAccepts (sqlEq x y)) then .t else .f

/-- SQL `DISTINCT`: keeps the first occurrence of each value, treating two `NULL`s as equal. -/
def sqlDistinct : List (Option Int) → List (Option Int)
  | []      => []
  | x :: xs => x :: (sqlDistinct xs).filter (fun z => !(optIntEqBool z x))

/-- SQL `SELECT x FROM r EXCEPT SELECT y FROM s`: set difference where `NULL` matches `NULL`. -/
def sqlExcept (xs ys : List (Option Int)) : List (Option Int) :=
  (sqlDistinct xs).filter (fun x => !(ys.any (fun y => optIntEqBool y x)))

/-- SQL `SELECT x FROM r INTERSECT SELECT y FROM s`: set intersection where `NULL` matches `NULL`. -/
def sqlIntersect (xs ys : List (Option Int)) : List (Option Int) :=
  (sqlDistinct xs).filter (fun x => ys.any (fun y => optIntEqBool y x))

/-- SQL `SELECT DISTINCT x FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.y = r.x)`. -/
def sqlDistinctNotExists (xs ys : List (Option Int)) : List (Option Int) :=
  sqlDistinct (xs.filter (fun x => whereAccepts (sqlNotExists x ys)))

/-- SQL `SELECT DISTINCT x FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.y = r.x)`. -/
def sqlDistinctExists (xs ys : List (Option Int)) : List (Option Int) :=
  sqlDistinct (xs.filter (fun x => whereAccepts (sqlExists x ys)))

theorem rule11_counterexample_except :
    sqlExcept [some 1, some 2, none] [some 2, none] = [some 1] := rfl

theorem rule11_counterexample_not_exists :
    sqlDistinctNotExists [some 1, some 2, none] [some 2, none] = [some 1, none] := rfl

/-- `EXCEPT` fails to match `DISTINCT` + `NOT EXISTS` when both columns can contain `NULL`:
`EXCEPT` matches `NULL` with `NULL` and drops it, whereas `s.y = r.x` evaluates to `UNKNOWN`
and `NOT EXISTS` keeps `NULL`. -/
theorem rule11_except_unsound_nullable :
    sqlExcept [some 1, some 2, none] [some 2, none] ≠
    sqlDistinctNotExists [some 1, some 2, none] [some 2, none] := by
  decide

theorem rule11_counterexample_intersect :
    sqlIntersect [some 1, some 2, none] [some 2, none] = [some 2, none] := rfl

theorem rule11_counterexample_exists :
    sqlDistinctExists [some 1, some 2, none] [some 2, none] = [some 2] := rfl

/-- `INTERSECT` fails to match `DISTINCT` + `EXISTS` when both columns can contain `NULL`:
`INTERSECT` matches `NULL` with `NULL` and keeps it, whereas `s.y = r.x` evaluates to `UNKNOWN`
and `EXISTS` drops `NULL`. -/
theorem rule11_intersect_unsound_nullable :
    sqlIntersect [some 1, some 2, none] [some 2, none] ≠
    sqlDistinctExists [some 1, some 2, none] [some 2, none] := by
  decide

private theorem list_filter_comm {α : Type} (p q : α → Bool) (xs : List α) :
    (xs.filter p).filter q = (xs.filter q).filter p := by
  induction xs with
  | nil => rfl
  | cons x xs ih =>
    simp only [List.filter]
    cases hp : p x <;> cases hq : q x <;> simp [List.filter, hp, hq, ih]

private theorem sqlDistinct_filter_comm (p : Option Int → Bool) (xs : List (Option Int)) :
    sqlDistinct (xs.filter p) = (sqlDistinct xs).filter p := by
  induction xs with
  | nil => rfl
  | cons x xs ih =>
    simp only [List.filter, sqlDistinct]
    cases hpx : p x
    · rw [ih]
      have hdrop : ∀ ys : List (Option Int),
          (ys.filter (fun z => !(optIntEqBool z x))).filter p = ys.filter p := by
        intro ys
        induction ys with
        | nil => rfl
        | cons y ys ihy =>
          simp only [List.filter]
          cases hne : optIntEqBool y x
          · simp only [Bool.not_false, List.filter]
            cases p y
            · exact ihy
            · exact congrArg (List.cons y) ihy
          · simp only [Bool.not_true]
            have heq : y = x := optIntEqBool_true_iff y x hne
            rw [heq, hpx]
            exact ihy
      rw [hdrop]
    · simp only [sqlDistinct]
      rw [ih, list_filter_comm]

private theorem list_filter_map_congr {α β : Type} (f : α → β) (p q : β → Bool) (xs : List α)
    (h : ∀ a, p (f a) = q (f a)) :
    (xs.map f).filter p = (xs.map f).filter q := by
  induction xs with
  | nil => rfl
  | cons x xs ih =>
    simp only [List.map, List.filter, h x]
    cases q (f x)
    · exact ih
    · exact congrArg (List.cons (f x)) ih

private theorem intEqBool_symm (a b : Int) : intEqBool a b = intEqBool b a := by
  unfold intEqBool
  cases h1 : Int.decEq a b with
  | isTrue heq =>
    subst heq
    cases h2 : Int.decEq a a with
    | isTrue _ => rfl
    | isFalse hne => exact False.elim (hne rfl)
  | isFalse hne =>
    cases h2 : Int.decEq b a with
    | isTrue heq => exact False.elim (hne heq.symm)
    | isFalse _ => rfl

private theorem any_optIntEq_some_eq (v : Int) (ys : List Int) :
    (ys.map some).any (fun y => optIntEqBool y (some v)) = ys.any (fun z => intEqBool v z) := by
  induction ys with
  | nil => rfl
  | cons y ys ih =>
    simp only [List.map, List.any]
    rw [ih]
    simp only [optIntEqBool]
    rw [intEqBool_symm y v]

private theorem sqlNotExists_some_eq_not_mem (v : Int) (ys : List Int) :
    whereAccepts (sqlNotExists (some v) (ys.map some)) =
    !((ys.map some).any (fun y => optIntEqBool y (some v))) := by
  rw [any_optIntEq_some_eq]
  simp only [sqlNotExists, any_whereAccepts_sqlEq_some]
  cases ys.any (fun z => intEqBool v z) <;> rfl

private theorem sqlExists_some_eq_mem (v : Int) (ys : List Int) :
    whereAccepts (sqlExists (some v) (ys.map some)) =
    (ys.map some).any (fun y => optIntEqBool y (some v)) := by
  rw [any_optIntEq_some_eq]
  simp only [sqlExists, any_whereAccepts_sqlEq_some]
  cases ys.any (fun z => intEqBool v z) <;> rfl

/-- `EXCEPT` and `DISTINCT` + `NOT EXISTS` are universally equivalent when both columns are `NOT NULL`. -/
theorem rule11_except_sound_not_null (xs ys : List Int) :
    sqlExcept (xs.map some) (ys.map some) = sqlDistinctNotExists (xs.map some) (ys.map some) := by
  unfold sqlExcept sqlDistinctNotExists
  rw [← sqlDistinct_filter_comm]
  congr 1
  exact list_filter_map_congr some _ _ xs (fun v => (sqlNotExists_some_eq_not_mem v ys).symm)

/-- `INTERSECT` and `DISTINCT` + `EXISTS` are universally equivalent when both columns are `NOT NULL`. -/
theorem rule11_intersect_sound_not_null (xs ys : List Int) :
    sqlIntersect (xs.map some) (ys.map some) = sqlDistinctExists (xs.map some) (ys.map some) := by
  unfold sqlIntersect sqlDistinctExists
  rw [← sqlDistinct_filter_comm]
  congr 1
  exact list_filter_map_congr some _ _ xs (fun v => (sqlExists_some_eq_mem v ys).symm)


/- ## Rule 12: `AVG(x)` to `SUM(x) / COUNT(*)` -/

def sqlSum (rows : List (Option Int)) : Int :=
  rows.foldl (fun acc x => match x with | some v => acc + v | none => acc) 0

def sqlAvg (rows : List (Option Int)) : Option (Int × Nat) :=
  let n := sqlCountCol rows
  if n = 0 then none else some (sqlSum rows, n)

def sqlSumDivCountStar (rows : List (Option Int)) : Option (Int × Nat) :=
  if sqlCountCol rows = 0 then none else some (sqlSum rows, sqlCountStar rows)

theorem rule12_counterexample_avg :
    sqlAvg [some 4, none] = some (4, 1) := rfl

theorem rule12_counterexample_sum_div_count_star :
    sqlSumDivCountStar [some 4, none] = some (4, 2) := rfl

/-- Rule 12 fails on nullable columns: `AVG(x)` divides by `COUNT(x)` (1), while `SUM(x) / COUNT(*)` divides by `COUNT(*)` (2). -/
theorem rule12_unsound_nullable :
    sqlAvg [some 4, none] ≠ sqlSumDivCountStar [some 4, none] := by
  decide

/-- Rule 12 is universally sound when the column has a `NOT NULL` constraint (including empty tables). -/
theorem rule12_sound_not_null (rows : List Int) :
    sqlAvg (rows.map some) = sqlSumDivCountStar (rows.map some) := by
  simp only [sqlAvg, sqlSumDivCountStar, rule02_sound_not_null]

/- ## Rule 15: `IS DISTINCT FROM` to `<>` and `IS NOT DISTINCT FROM` to `=` -/

/-- SQL `a IS DISTINCT FROM b` (SQLite `a IS NOT b`) returns `TRUE` for a single `NULL`. -/
def sqlIsDistinctFrom (a b : Option Int) : SQLBool :=
  if optIntEqBool a b then .f else .t

/-- SQL `a IS NOT DISTINCT FROM b` (SQLite `a IS b`) returns `TRUE` for two `NULL`s. -/
def sqlIsNotDistinctFrom (a b : Option Int) : SQLBool :=
  if optIntEqBool a b then .t else .f

/-- `1 IS DISTINCT FROM NULL` is `TRUE`, while `1 <> NULL` is `UNKNOWN` and fails `WHERE`. -/
theorem rule15_distinct_unsound_nullable :
    whereAccepts (sqlIsDistinctFrom (some 1) none) ≠
    whereAccepts (sqlNeq (some 1) none) := by
  decide

/-- `NULL IS NOT DISTINCT FROM NULL` is `TRUE`, while `NULL = NULL` is `UNKNOWN` and fails `WHERE`. -/
theorem rule15_not_distinct_unsound_nullable :
    whereAccepts (sqlIsNotDistinctFrom none none) ≠ whereAccepts (sqlEq none none) := by
  decide

theorem rule15_distinct_sound_not_null (a b : Int) :
    sqlIsDistinctFrom (some a) (some b) = sqlNeq (some a) (some b) := rfl

theorem rule15_not_distinct_sound_not_null (a b : Int) :
    sqlIsNotDistinctFrom (some a) (some b) = sqlEq (some a) (some b) := rfl

/- ## Correlated COUNT(*) = 0 and the missing group (#25)

The lists contain non-null d.id and e.d_id values. GROUP BY e.d_id gives
at most one group per key, so a lookup suffices for each occurrence of d.id.
-/

private def matchingChildren (id : Int) (children : List Int) : List (Option Int) :=
  (children.filter (fun key => intEqBool key id)).map some

/-- A scalar aggregate counts even the empty input. -/
def correlatedCountZero (parents children : List Int) : List Int :=
  parents.filter fun id => sqlCountStar (matchingChildren id children) == 0

/-- Lookup of the grouped count. An empty input produces no group. -/
private def groupedCount (id : Int) (children : List Int) : Option Int :=
  let rows := matchingChildren id children
  if rows.isEmpty then none else some (Int.ofNat (sqlCountStar rows))

/-- INNER JOIN drops missing groups before testing c.n = 0. -/
def innerJoinCountZero (parents children : List Int) : List Int :=
  parents.filter fun id =>
    match groupedCount id children with
    | none => false
    | some n => whereAccepts (sqlEq (some n) (some 0))

/-- LEFT JOIN supplies NULL for a missing count, then COALESCE supplies zero. -/
def leftJoinCountZero (parents children : List Int) : List Int :=
  parents.filter fun id =>
    whereAccepts (sqlEq (sqlCoalesce (groupedCount id children) (some 0)) (some 0))

theorem countZero_unsound_inner_join :
    correlatedCountZero [1, 2] [1] = [2] ∧ innerJoinCountZero [1, 2] [1] = [] := by
  decide

/-- Each parent occurrence is preserved independently, including duplicate ids. -/
theorem countZero_sound_left_join (parents children : List Int) :
    correlatedCountZero parents children = leftJoinCountZero parents children := by
  unfold correlatedCountZero leftJoinCountZero
  apply congrArg (fun p : Int → Bool => parents.filter p)
  funext id
  unfold groupedCount
  cases matchingChildren id children <;> rfl

/- ## Rule 14: `SUM(a + b)` to `SUM(a) + SUM(b)` -/

/-- SQL `SUM` over a nullable column: `NULL` rows are skipped, and no non-`NULL` row gives `NULL`. -/
def sumNonNull (xs : List (Option Int)) : Option Int :=
  match xs.filterMap id with
  | [] => none
  | ys => some ys.sum

/-- `SUM(a + b)` over paired rows. -/
def sqlSumAdd (rows : List (Option Int × Option Int)) : Option Int :=
  sumNonNull (rows.map fun r => sqlAdd r.1 r.2)

/-- `SUM(a) + SUM(b)` over the same paired rows. -/
def sqlSumPlusSum (rows : List (Option Int × Option Int)) : Option Int :=
  sqlAdd (sumNonNull (rows.map Prod.fst)) (sumNonNull (rows.map Prod.snd))

theorem rule14_unsound_nullable :
    sqlSumAdd [(some 1, some 10), (some 2, none)] = some 11 ∧
    sqlSumPlusSum [(some 1, some 10), (some 2, none)] = some 13 := by
  decide

theorem sumNonNull_map_some {α : Type} (rows : List α) (f : α → Int) :
    sumNonNull (rows.map fun r => some (f r)) =
      if rows = [] then none else some (rows.map f).sum := by
  have hfilter : (rows.map fun r => some (f r)).filterMap id = rows.map f := by
    induction rows with
    | nil => rfl
    | cons r rs ih => simp [ih]
  unfold sumNonNull
  rw [hfilter]
  cases rows <;> simp

theorem sum_pairs_add (rows : List (Int × Int)) :
    (rows.map fun r => r.1 + r.2).sum = (rows.map Prod.fst).sum + (rows.map Prod.snd).sum := by
  induction rows with
  | nil => rfl
  | cons r rs ih => simp only [List.map_cons, List.sum_cons, ih]; ac_rfl

/-- The NOT NULL case, including the empty table, where both sides are `NULL`. -/
theorem rule14_sound_not_null (rows : List (Int × Int)) :
    sqlSumAdd (rows.map fun r => (some r.1, some r.2)) =
      sqlSumPlusSum (rows.map fun r => (some r.1, some r.2)) := by
  unfold sqlSumAdd sqlSumPlusSum
  simp only [List.map_map, Function.comp_def, sqlAdd, sumNonNull_map_some]
  by_cases h : rows = []
  · subst h
    simp
  · simp only [h, ite_false, sum_pairs_add]

end SqlScorecard
