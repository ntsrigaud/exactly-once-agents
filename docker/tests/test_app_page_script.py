"""What the shop's page and the operations page do (tickets 5.5, #169, 5.6, #170, 5c.4, #206, 5d.2,
#208, 6c.3, #243, and 6c.4, #244), run in Node.js.

`page_harness.js` runs the scripts that a page of `src/eoa/app/static/` names on the page's own
elements, with a stand-in for the document and for the server, and checks one scenario at a time.
The scenarios are in `page/`, a file for each part of the shop's page and one for the operations
page, and each file has its list here (#269).
Of the shop: how the menu is narrowed, how the basket is filled by hand, with the milk of a drink,
by the barista and from an earlier order, and how its last change is undone, how the barista's
answers are shown, chosen again, waited for and stopped, that the order shown
is the server's, that a double click confirms once, that a value holding markup stays text, what
each outcome shows, and that nothing of another order or another user is left on the page. Of the
operations page: that a choice is shown once the server has it, how orders and charges are
compared, how an order's steps are shown, and which step of two orders is the first to differ.
No browser is started: the look of the page is for a person. Without `node` these tests skip;
`tests/unit/app/test_app_page.py` and the files beside it read the files everywhere.

Run: make docker-test
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1] / "src")]

from eoa.model import words  # noqa: E402
from eoa.shop import catalogue  # noqa: E402

STATIC = HERE.parents[1] / "src" / "eoa" / "app" / "static"
HARNESS = HERE / "page_harness.js"
NODE = shutil.which("node")
MENU = (
    "the_shop_shows_its_products_the_assistant_the_basket_the_orders_and_the_statement",
    "products_that_cannot_be_read_are_said_and_the_orders_are_still_shown",
    "the_menu_is_narrowed_without_asking_the_server",
    "a_drink_is_added_with_the_milk_that_was_chosen",
    "a_card_says_how_many_of_it_are_in_the_basket",
    "a_card_says_of_a_drink_whether_it_has_no_caffeine_or_little",
)
BARISTA = (
    "an_answer_is_one_short_sentence_whatever_was_asked",
    "no_sentence_is_said_twice_in_a_row",
    "every_thing_to_check_is_asked_in_words_that_fit_the_product",
    "every_product_and_quantity_is_said_as_at_a_counter",
    "a_wish_is_refined_with_one_press",
    "a_product_that_was_added_is_named_with_what_to_do_next",
    "something_sweet_is_chosen_without_the_model",
    "what_was_refused_is_not_offered_again",
    "a_refusal_is_read_wherever_the_server_reads_one",
    "a_refused_milk_holds_until_it_is_taken_back",
    "a_refused_caffeine_holds_until_it_is_taken_back",
    "no_text_takes_a_refusal_back_and_the_label_is_pointed_to",
    "what_is_kept_after_a_failure_holds_every_refusal",
    "a_choice_on_a_card_refuses_nothing_for_the_talk",
    "an_older_card_of_what_is_refused_since_cannot_be_added",
    "what_is_read_as_a_refusal_at_first_goes_when_the_server_reads_none",
    "a_refusal_holds_while_the_barista_thinks_and_when_it_is_stopped",
    "an_order_after_a_refused_milk_is_to_be_checked",
    "an_order_after_a_refused_caffeine_is_to_be_checked",
    "what_was_refused_is_asked_when_it_is_added_from_the_menu",
    "a_refusal_after_the_product_was_added_is_asked_until_it_is_answered",
    "a_typed_yes_or_no_answers_what_is_asked_of_a_product_from_the_menu",
    "a_product_that_a_card_added_is_kept_or_taken_out_with_a_word",
    "a_typed_yes_keeps_what_an_order_is_asked_about",
    "a_question_about_a_refusal_goes_with_it_for_a_typed_order_too",
    "a_drink_that_has_no_milk_is_not_asked_about_its_milk",
    "what_a_price_button_says_is_what_is_shown",
    "a_decaf_is_never_said_to_be_without_caffeine",
    "a_typed_no_answers_the_question_that_was_asked",
    "a_typed_no_takes_out_only_what_the_text_added",
    "a_typed_no_to_an_offer_does_not_end_the_order",
    "the_basket_opens_with_the_function_of_checkout",
    "a_quantity_that_fits_in_part_is_said_as_it_is",
    "what_does_not_fit_the_new_label_goes_at_once",
    "a_milk_that_the_shop_does_not_have_is_said",
    "that_s_all_opens_the_basket_and_orders_nothing",
    "each_mark_is_said_beside_a_control_that_changes_it",
    "a_milk_for_which_there_is_no_room_leaves_the_answer_as_it_was",
    "a_text_that_cannot_be_used_is_answered_with_one_question",
    "a_new_turn_is_brought_into_sight_in_the_talk_and_takes_no_focus",
    "what_the_customer_reads_stays_and_a_button_leads_to_the_newest_message",
    "a_press_in_an_older_answer_moves_no_page_and_what_came_of_it_is_seen",
    "a_refusal_whose_question_takes_room_on_the_page_leaves_the_field_in_its_place",
    "the_header_leads_back_to_the_field_of_the_barista",
    "one_press_begins_a_new_talk_and_the_basket_stays",
    "a_typed_yes_does_not_answer_a_question_from_before_the_new_talk_was_begun",
    "a_payment_that_goes_on_is_not_touched_by_a_new_talk",
    "nothing_of_the_talk_is_left_for_the_next_user",
    "a_wish_is_answered_with_products_and_adds_nothing",
    "the_nearest_products_are_not_shown_as_a_fit",
    "a_highest_price_that_was_not_understood_can_be_set",
    "a_product_of_the_barista_is_added_with_one_press",
    "a_label_that_is_removed_chooses_again_without_the_model",
    "what_is_left_out_has_one_label_and_each_way_to_remove_it_stays",
    "a_refused_milk_that_was_picked_on_a_card_gives_way_to_one_that_fits",
    "a_label_that_could_not_be_removed_comes_back_with_the_reason",
    "a_follow_up_sends_what_was_shown_last",
    "a_product_that_was_shown_is_added_with_the_milk_of_its_card",
    "another_milk_than_that_of_the_card_is_to_be_checked",
    "the_changed_basket_is_shown_beside_what_was_added_and_can_be_undone",
    "an_answer_that_comes_after_a_change_by_hand_adds_to_what_is_there_then",
    "a_word_with_two_meanings_offers_the_other_product",
    "a_refused_milk_is_kept_when_the_other_product_is_taken",
    "a_double_click_takes_the_other_product_once",
    "an_example_starts_the_talk",
    "a_message_is_sent_with_enter_and_never_blank",
    "the_assistant_fills_the_basket_beside_what_is_there",
    "what_does_not_fit_of_the_assistant_s_lines_is_said",
    "lines_to_check_are_marked_with_the_reason_in_words",
    "a_refusal_shows_its_reason_and_adds_nothing",
    "the_page_stays_usable_while_the_assistant_reads",
    "a_message_that_is_stopped_changes_nothing_however_late_its_answer_is",
    "after_a_stop_and_after_a_long_wait_the_page_says_to_wait_and_to_use_the_menu",
    "without_the_assistant_an_order_is_made_by_hand",
    "a_late_answer_of_the_model_is_not_shown_to_the_next_user",
    "a_session_that_ends_while_the_barista_thinks_leaves_nothing_of_the_talk",
)
CHECKOUT = (
    "a_basket_is_filled_changed_and_emptied_by_hand",
    "the_basket_keeps_within_its_limits_and_says_so",
    "what_is_said_of_a_full_basket_goes_with_the_next_change",
    "the_same_drink_with_another_milk_is_another_line",
    "the_last_change_of_the_basket_can_be_undone",
    "an_earlier_order_is_put_into_the_basket_at_today_s_prices",
    "that_today_s_prices_apply_to_an_order_placed_again_can_be_seen",
    "an_order_of_an_earlier_day_has_its_date_beside_its_time",
    "confirms_the_order_the_server_stored",
    "the_milk_of_a_line_is_changed_in_the_basket",
    "one_press_pays_the_order_that_the_sheet_showed",
    "an_order_that_is_not_what_the_sheet_showed_takes_a_second_press",
    "a_basket_that_changes_before_the_answer_is_a_difference",
    "a_double_press_on_pay_starts_one_payment",
    "a_lost_answer_to_the_one_press_offers_the_same_order_alone",
    "beside_a_payment_that_may_have_started_a_new_order_takes_a_second_press",
    "a_refusal_of_the_one_press_says_what_to_do",
    "an_order_said_to_be_paid_already_is_looked_for_before_its_basket_is_paid_again",
    "a_press_of_an_earlier_user_shows_the_next_one_nothing",
    "a_slow_answer_of_an_earlier_payment_is_said_beside_the_next_pay",
    "an_earlier_payment_that_the_list_has_is_known_before_its_answer",
    "a_late_refusal_of_an_earlier_payment_is_said_of_that_one",
    "an_earlier_payment_that_is_refused_while_the_next_order_is_made_is_named",
    "an_earlier_payment_that_is_answered_while_the_next_order_is_made_comes_first",
    "a_payment_that_was_found_holds_the_next_press_until_the_user_has_seen_it",
    "how_a_payment_ended_is_said_in_a_sheet_that_shows_something_else",
    "what_the_order_holds_is_compared_with_the_basket_as_it_is_now",
    "a_later_list_settles_an_order_that_was_too_old",
    "what_was_read_before_a_payment_is_not_said_after_it",
    "a_payment_that_the_page_reads_again_is_not_said_to_be_given_up",
    "closing_the_sheet_hides_nothing_of_a_payment",
    "a_lost_answer_is_said_when_the_sheet_is_closed_too",
    "the_focus_goes_into_a_sheet_and_back",
    "a_click_beside_a_sheet_closes_it_as_its_button_does",
    "a_double_click_on_what_opens_a_sheet_leaves_it_open",
    "the_rest_of_a_double_click_that_opened_a_sheet_does_nothing_in_it",
    "a_press_that_is_not_all_beside_a_sheet_leaves_it_open",
    "a_payment_goes_on_after_a_click_beside_the_sheet_and_its_end_is_told",
    "the_basket_opens_with_its_first_line_in_sight",
    "no_press_that_takes_its_own_control_away_loses_the_focus",
    "the_orders_and_the_statement_have_a_sheet_of_their_own",
    "see_what_happened_leads_to_the_very_order",
    "the_milk_of_a_drink_is_shown_wherever_the_order_is",
    "the_steps_of_an_order_are_shown_as_they_are_recorded",
    "a_refused_order_says_why_and_shows_nothing_to_pay",
    "an_order_that_is_not_answered_is_said_to_have_charged_nothing",
    "a_basket_that_changed_beside_an_order_is_said",
    "what_was_paid_leaves_the_basket_and_nothing_else_does",
    "a_double_click_confirms_once",
    "an_order_charged_twice_shows_both_charges",
    "an_order_charged_once_shows_one_charge",
    "busy_keeps_the_order",
    "an_old_order_is_taken_off_the_screen",
    "an_unpaid_order_is_not_listed_among_the_orders",
    "a_lost_answer_says_the_payment_may_have_started",
    "a_payment_not_ended_is_read_again_until_it_has_ended",
    "the_text_is_that_of_the_order_shown_when_two_ended_alike",
    "the_text_says_whether_the_failed_payment_shown_was_charged",
    "an_amount_is_shown_in_dollars_and_cents_whatever_its_size",
    "a_payment_that_was_going_when_the_page_was_loaded_is_read_until_it_has_ended",
    "a_payment_that_ends_after_a_reload_is_said_as_without_it",
    "a_payment_that_ended_during_the_reload_is_said_too",
    "each_payment_that_goes_on_after_a_reload_is_said",
    "a_confirmation_that_was_on_its_way_at_the_reload_is_said_once_it_shows",
    "the_basket_is_there_again_after_a_reload",
    "only_the_product_its_option_and_the_quantity_are_kept_of_a_basket",
    "what_is_not_sold_any_more_is_left_out_of_a_kept_basket_and_said",
    "a_kept_basket_that_cannot_be_read_is_dropped_without_a_word",
    "the_kept_basket_of_another_user_is_not_shown",
    "what_was_paid_never_comes_back_into_a_kept_basket",
    "what_was_found_to_be_paid_is_not_taken_out_of_the_kept_basket_twice",
    "a_basket_that_cannot_be_kept_does_not_break_the_page",
    "a_poll_that_finds_nothing_new_is_not_read_out",
    "another_order_s_card_is_not_left_while_the_next_is_read",
    "a_late_order_is_not_shown_to_the_next_user",
    "a_late_confirmation_changes_nothing_for_the_next_user",
    "a_confirmation_takes_only_its_own_order_off_the_screen",
    "a_late_list_is_not_shown_to_the_next_user",
    "an_older_list_does_not_replace_a_newer_one",
    "an_earlier_order_s_result_is_labelled_until_the_new_one_is_confirmed",
    "an_order_confirmed_before_a_newer_one_is_an_earlier_one",
    "an_application_that_cannot_be_reached_after_a_confirmation_is_said_and_tried_again",
    "what_cannot_be_read_is_not_said_of_another_order_or_user",
    "a_payment_whose_confirmation_was_lost_is_an_earlier_one_after_a_refused_order",
    "without_an_order_of_this_page_no_order_is_called_an_earlier_one",
    "a_payment_whose_confirmation_was_lost_is_looked_for_and_shown",
    "a_payment_that_does_not_show_is_given_up_and_said",
    "what_is_said_of_a_lost_payment_can_be_dismissed_once_the_search_has_ended",
    "a_dismissed_payment_is_not_carried_to_the_next_order",
    "after_a_dismissed_notice_one_press_on_pay_does_not_pay_the_basket_again",
    "a_dismissed_payment_is_said_when_the_session_ends",
    "another_order_alike_is_not_taken_for_the_lost_one",
    "a_lost_payment_is_found_after_a_second_confirmation_was_lost_too",
    "a_new_order_ends_the_search_for_a_lost_payment",
    "a_lost_payment_given_up_is_said_beside_a_new_order_until_the_user_has_looked",
    "a_lost_payment_is_said_while_another_order_is_shown_and_when_it_is_found",
    "a_cancelled_order_is_not_said_to_be_there_to_confirm_again",
    "a_payment_that_may_have_started_is_said_when_the_session_ends",
    "a_list_that_another_read_replaced_is_not_said_to_have_been_read",
    "a_later_answer_of_the_server_settles_a_lost_confirmation",
    "an_error_of_the_server_does_not_say_that_no_payment_started",
    "a_confirmation_lost_after_a_newer_order_is_said_and_takes_nothing_over",
    "a_result_that_was_read_stays_known_when_only_the_list_fails",
    "a_list_read_for_another_session_does_not_say_that_nothing_was_done",
    "the_result_follows_the_list_when_it_says_the_payment_has_ended",
    "an_interrupted_payment_is_not_read_for_ever_and_can_be_read_again",
)
ACCOUNT = (
    "an_account_of_an_earlier_consent_text_is_told_what_to_do",
    "every_value_is_shown_as_text",
    "an_account_is_created_with_the_consent_that_was_shown",
    "a_visitor_is_shown_one_form_and_can_change_to_the_other",
    "without_the_text_on_what_is_stored_no_account_is_made",
    "a_logout_is_at_the_end_of_the_page_too",
    "what_is_said_of_a_payment_stays_when_the_form_changes",
    "the_focus_is_not_lost_between_the_account_and_the_shop",
    "an_account_is_deleted_with_its_password",
    "a_wrong_password_at_the_deletion_is_said_to_be_that",
    "what_another_tab_s_user_ordered_is_not_shown_under_the_old_name",
    "nothing_of_a_user_is_left_for_the_next",
    "an_expired_session_takes_everything_of_the_user_off_the_page",
    "a_session_that_ends_by_itself_says_that_the_basket_was_emptied",
    "a_session_that_ended_before_a_reload_has_emptied_the_basket_and_says_so",
    "nothing_of_a_basket_is_kept_after_a_logout_or_the_account_s_deletion",
    "a_session_that_changed_in_another_tab_is_read_again_and_keeps_the_basket",
)
OPERATIONS = (
    "an_order_charged_more_than_once_is_marked_with_the_amount_taken_too_much",
    "orders_not_ended_or_not_charged_are_said_and_not_called_charged_once",
    "an_opened_order_shows_its_steps_in_the_server_s_words",
    "the_milk_of_a_drink_is_shown_on_the_operations_page",
    "a_newer_order_is_opened_unless_the_user_chose_another_and_then_it_is_said",
    "a_link_opens_the_order_that_it_names",
    "a_link_to_what_is_not_there_shows_the_page_as_before",
    "the_order_of_a_link_waits_for_the_login",
    "a_tab_that_the_shop_opened_keeps_no_copy_of_the_basket",
    "the_shop_s_own_tab_keeps_its_basket_until_the_logout",
    "an_order_has_the_time_that_the_shop_gives_it",
    "an_order_of_an_earlier_day_has_its_date_on_the_operations_page",
    "an_order_is_called_paid_only_when_it_was_charged",
    "a_failure_is_called_chosen_and_not_said_to_have_happened",
    "steps_read_while_the_agent_host_was_away_are_read_again_by_themselves",
    "the_steps_stay_up_to_date_while_the_order_runs",
    "reading_ends_and_a_button_reads_again",
    "the_end_of_the_reading_says_why_it_ended",
    "a_reading_that_finds_nothing_new_writes_nothing",
    "two_orders_with_the_same_failure_stand_side_by_side_with_the_first_difference_marked",
    "the_first_difference_is_told_of_two_ended_orders_only",
    "a_difference_is_not_marked_while_one_of_the_two_still_runs",
    "two_orders_are_compared_only_when_both_records_are_whole",
    "what_is_missing_for_a_pair_is_said_with_how_to_make_it",
    "the_latest_pair_is_shown_until_others_are_chosen",
    "a_pair_chosen_by_hand_stays_and_a_newer_one_is_said",
    "what_went_wrong_and_what_the_customer_paid_is_said_in_one_sentence",
    "why_is_not_said_when_the_records_do_not_prove_it",
    "nothing_of_a_user_is_left_on_the_operations_page_for_the_next",
    "a_late_timeline_is_not_shown_to_the_next_user_or_for_another_order",
    "every_value_on_the_operations_page_is_shown_as_text",
    "what_the_next_order_will_meet_is_said_in_words",
    "a_failure_that_an_order_used_up_is_not_shown_as_chosen_any_more",
    "a_choice_is_shown_as_chosen_only_once_the_server_has_confirmed_it",
    "a_choice_made_while_another_is_on_its_way_is_sent_after_it",
    "each_choice_is_sent_alone_and_one_taken_back_is_sent_too",
    "a_double_click_on_a_choice_sends_it_once",
    "a_choice_made_while_the_settings_are_read_after_a_lost_answer_is_sent_by_itself",
    "a_choice_that_waited_behind_one_that_failed_is_given_up_and_named",
    "an_older_reading_does_not_undo_a_choice",
    "a_refused_choice_is_said_and_the_stored_one_stays",
    "a_choice_without_an_answer_is_said_and_what_is_stored_is_read_again",
    "without_a_session_the_operations_page_leads_to_the_login",
    "an_expired_session_leads_from_the_operations_page_to_the_login",
    "a_late_choice_changes_nothing_for_the_next_user",
    "an_earlier_user_s_choices_send_nothing_beside_the_next_user_s",
    "another_tab_s_user_is_not_shown_under_the_old_name_on_the_operations_page",
)
# Each page with the files of `page/` that are about it, and the scenarios of each.
PAGES = {
    "index.html": {"menu": MENU, "barista": BARISTA, "checkout": CHECKOUT, "account": ACCOUNT},
    "operations.html": {"operations": OPERATIONS},
}

# The texts of the barista's scenarios on the whole menu that are wishes.
WISHES = (
    "something hot",
    "something iced",
    "something strong",
    "something to eat",
    "some beans",
    "something hot with oat milk",
    "something hot with milk",
    "something hot without milk",
    "something with caffeine",
    "something hot with oat milk, I am allergic to dairy",
    "something hot, I am allergic to dairy",
    "something warm and creamy",
    "something hot, does it have milk?",
    "something sweet, I can't have dairy",
    "a little sweet, no caffeine",
    "something hot, no caffeine",
    "iced, no caffeine",
)
# Words for a denial beside those of `eoa.model.words`: of health, and misspelt or in two words.
DENIALS = (
    *("allergic", "alergic", "intolerant", "intolerent", "sick", "pregnant", "stomac", "migraine"),
    *("whitout", "nothin", "can't", "can`t", "don\u2019t", "can t", "donot", "havenot", "w/o"),
    *("w/out", "with-out", "sans", "0", "0%", "nil", "instead of", "anything but", "too much"),
    *("gave up", "done with", "as little"),
)
SENTENCES = (
    *("something warm, {0} {1}", "{1} {0}", "{1}? {0} thanks", "{0} nuts, eggs and {1}"),
    *("I {0} to have {1}, what is there", "my wife said {0}. a tea with {1}, not too sweet"),
)
THINGS = ("milk", "lactose", "creamy", "oat milk", "caffeine")
REFUSALS = (
    *("milk gives me wind", "milk turns me into a balloon", "caffeine keeps me up", "vegan please"),
    *("a milkfree tea", "a dairy-free cake", "nondairy", "nomilk", "a lactosfree drink"),
    *("a plant-based cake", "a plant based cake", "black coffee", "a black cofee", "soy milk"),
    *("almond-milk", "goat's milk", "a nut based milk", "take the milk out", "keep out the milk"),
    *("milk? keep it out", "take the sugar and milk out", "too milky for me", "no sugar, milk"),
    *("no caffiene", "without cafeine", "uncaffeinated", "something decaf", "a dcaf tea"),
    *("no mlik", "no diary", "I am lactos intolerant", "milk is bad for me"),
    *("milk makes tea worse", "oat milk, but not hot milk"),
    *("allergic to milk and want oat milk", "a chai with oat milk, no dairy", "no caffeine, milk"),
    *("not sweet, oat milk, no milk", "oat milk, not sweet, I avoid dairy", "no hot milk"),
)
# Here the page is to read just what the server reads: a "no" ends with what it is said of.
EXACT = (
    *("something warm, not too strong, under $5", "a flat white with oat milk", "no sugar please"),
    *("a latte with milk please", "two bags of dark roast and a mug", "something with caffeine"),
    *("an oat milk latte for me", "a flat white with whole milk, no sugar"),
    *("oat milk, no caffeine", "no sugar, oat milk"),
    *("something hot with oat milk, not too sweet please", "a flat white with milk and no sugar"),
    *("something hot with oat milk, not too sweet", "no sugar and a flat white with milk"),
    *("not too sweet, with milk", "no sugar but milk please", "a latte with milk, nothing over $5"),
    *("a flat white with milk, no more than 5 dollars", "I'm not sure. A flat white with milk"),
    *("I don't know, a drink with milk", "a flat white with milk, sugar-free"),
    *("it shouldn't be too sweet, with milk", "a latte with milk, not very hot thanks"),
    *("a flat white with milk, no caffeine", "an espresso without milk, with caffeine"),
    *("no sugar, milk", "no caffeine, milk", "no sugar or milk", "no milk, sugar or caffeine"),
    *("a chai with milk, no sugar\ntwo mugs", "a flat white, no milk", "not too sweet and no milk"),
    *("not too sweet, with milk, but I am allergic to caffeine", "a mint tea, no milk please"),
)


def read_of(text: str) -> list[str]:
    """What the server's code reads as refused in `text`, also the cow's milk beside oat milk."""
    read = words.read(text)
    refused = [field for field in ("caffeine", "milk") if read.get(field) == {"no"}]
    if words.refusal(text) and "milk" not in refused:
        refused.append("milk")
    return refused


def for_the_barista() -> dict[str, object]:
    """What the server's own code says of the menu, of `WISHES` and of what many texts refuse."""
    texts = [
        sentence.format(denial, thing)
        for denial in (*sorted(words._REFUSING), *DENIALS)
        for sentence in SENTENCES
        for thing in THINGS
    ]
    readings = [{"text": text, "refused": read_of(text)} for text in (*texts, *REFUSALS)]
    return {
        "menu": {
            "groups": [{"group_id": each, "name": name} for each, name in catalogue.GROUPS.items()],
            "facts": {
                fact: {value: said for value, said in values.items() if said}
                for fact, values in catalogue.FACTS.items()
            },
            "products": [
                {
                    "product_id": each.product_id,
                    "name": each.name,
                    "description": each.description,
                    "price_cents": each.price_cents,
                    "group": each.group,
                    "facts": {fact: getattr(each.facts, fact) for fact in catalogue.FACTS},
                    "options": [
                        {"option_id": option.option_id, "option_name": option.name}
                        for option in each.options
                    ],
                }
                for each in catalogue.MENU.values()
            ],
            "max_lines": catalogue.LINES_MAX,
            "max_quantity": catalogue.QUANTITY_MAX,
        },
        "wishes": {text: words.wished(text, ()) for text in WISHES},
        "readings": [each for each in readings if each["refused"]],
        "exact": [{"text": text, "refused": read_of(text)} for text in EXACT],
    }


VOID = {"br", "hr", "img", "input", "link", "meta"}  # they hold nothing and have no end


class Elements(HTMLParser):
    """The page's elements that have an id, each with the id of the nearest one that holds it."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[dict[str, object]] = []
        self.open: list[tuple[str, str]] = []  # the elements around, each with its id or ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if "id" in given:
            within = next((each for _, each in reversed(self.open) if each), "")
            self.found.append({"id": given["id"], "tag": tag, "attrs": given, "within": within})
        if tag not in VOID:
            self.open.append((tag, given.get("id", "")))

    def handle_endtag(self, tag: str) -> None:
        if tag not in VOID:
            opened, _ = self.open.pop()
            assert opened == tag, f"<{opened}> is ended by </{tag}>"


@unittest.skipIf(NODE is None, "node is not installed on this host")
class PageScript(unittest.TestCase):
    def node(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(NODE), str(HARNESS), *arguments],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_the_list_here_is_the_harness_s(self) -> None:
        listed = self.node("", "", "--list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        here = {part: list(each) for parts in PAGES.values() for part, each in parts.items()}
        self.assertEqual(json.loads(listed.stdout), here)
        # And no file of the directory is left out.
        self.assertEqual({path.stem for path in (HERE / "page").iterdir()}, set(here))

    def test_the_scenarios_of_money_read_only_what_the_customer_sees(self) -> None:
        # An element keeps its text while it is hidden; the harness's `textOf` fails then.
        scenarios = (HERE / "page" / "checkout.js").read_text(encoding="utf-8")
        self.assertNotIn('").textContent', scenarios)

    def test_the_notices_say_what_the_scenarios_show_them_for(self) -> None:
        # The harness has the page's elements without their text, so the words are read here.
        page = " ".join((STATIC / "index.html").read_text(encoding="utf-8").split())
        for name, parts in (
            ("result-earlier", ("an earlier order",)),
            ("result-unread", ("cannot be reached", "keeps trying", "Do not pay again")),
            ("reading-ended", ("not known yet", "has stopped reading", "Do not pay again")),
            ("deleted", ("Your account was deleted",)),
            ("order-uncharged", ("Nothing has been charged for this order yet",)),
            ("order-changed", ("basket has changed", "what is shown here")),
            ("products-none", ("could not be read", "Reload")),
            # A page that is loaded again knows nothing of the confirmation it had sent, so
            # what to do then is always there, beside the list.
            ("orders-hint", ("loaded again", "before you pay again", "may have started")),
        ):
            told = page.partition(f'id="{name}"')[2].partition("</p>")[0]
            for each in parts:
                with self.subTest(name, words=each):
                    self.assertIn(each, told)

    def run_each_scenario_of(self, name: str) -> None:
        page = Elements()
        page.feed((STATIC / name).read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as folder:
            elements = Path(folder) / "elements.json"
            elements.write_text(json.dumps(page.found), encoding="utf-8")
            if "barista" in PAGES[name]:
                given = json.dumps(for_the_barista())
                (Path(folder) / "barista.json").write_text(given, encoding="utf-8")
            for part, scenarios in PAGES[name].items():
                for scenario in scenarios:
                    with self.subTest(scenario, part=part):
                        result = self.node(str(STATIC), str(elements), scenario)
                        self.assertEqual(result.returncode, 0, result.stderr)

    def test_each_scenario_of_the_page(self) -> None:
        self.run_each_scenario_of("index.html")

    def test_each_scenario_of_the_operations_page(self) -> None:
        self.run_each_scenario_of("operations.html")


if __name__ == "__main__":
    unittest.main()
