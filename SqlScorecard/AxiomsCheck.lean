-- Copyright 2026 Zuhal Karadavut
-- SPDX-License-Identifier: Apache-2.0

import SqlScorecard.Rules

/-
# Constructive Axiom Audit

Prints the exact axiom dependencies for every theorem in the 10-rule scorecard.
Zero `sorryAx` and zero `Classical.choice` must appear.
-/
open SqlScorecard

#print axioms rule01_unsound_nullable
#print axioms rule01_unsound_outer_null
#print axioms rule01_sound_not_null
#print axioms rule01_unsound_guarded_nullable
#print axioms rule01_sound_guarded

#print axioms rule02_unsound_nullable
#print axioms rule02_sound_not_null

#print axioms rule03_sound_always
#print axioms rule03_sound_where

#print axioms rule04_unsound_nullable
#print axioms rule04_sound_not_null
#print axioms rule04_sound_not_null_where

#print axioms rule05_unsound_outer_join
#print axioms rule05_sound_when_total

#print axioms rule06_sound_in_where
#print axioms rule06_unsound_as_3vl

#print axioms rule07_not_in_with_null_always_false
#print axioms rule07_unsound_nullable
#print axioms rule07_sound_without_null

#print axioms rule08_sound_always
#print axioms rule08_sound_where

#print axioms rule09_unsound_nullable
#print axioms rule09_unsound_second_null
#print axioms rule09_sound_not_null

#print axioms rule10_unsound_nullable
#print axioms rule10_sound_not_null
#print axioms rule10_sound_not_null_where

#print axioms rule11_except_unsound_nullable
#print axioms rule11_except_sound_not_null
#print axioms rule11_intersect_unsound_nullable
#print axioms rule11_intersect_sound_not_null
#print axioms rule12_counterexample_avg
#print axioms rule12_counterexample_sum_div_count_star
#print axioms rule12_unsound_nullable
#print axioms rule12_sound_not_null

#print axioms rule14_unsound_nullable
#print axioms rule14_sound_not_null

#print axioms rule15_distinct_unsound_nullable
#print axioms rule15_not_distinct_unsound_nullable
#print axioms rule15_distinct_sound_not_null
#print axioms rule15_not_distinct_sound_not_null

#print axioms countZero_unsound_inner_join
#print axioms countZero_sound_left_join
