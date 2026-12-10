# AeroSentinel test report

Generated 2026-12-10 20:38 by `python tests/audit_report.py` · Python 3.13.18 · Linux

Every status below is read from pytest's JUnit XML for this run. Expected and actual values are the ones each audit test recorded while it ran.

## Summary

| Executed | Passed | Failed | Errors | Skipped | Duration | pytest exit code |
|---|---|---|---|---|---|---|
| 379 | 379 | 0 | 0 | 0 | 16.2 s | 0 |

## Failures found by the audit and fixed

First full run with the audit tests: 340 executed, 336 passed, 4 failed. Each failure was a real defect in the application code; the tests were not changed to make them pass.

| Test | Before fix (recorded actual) | Root cause and fix | Now |
|---|---|---|---|
| `test_telemetry_rejects_out_of_order_times` | accepted (treated 09:59 as next day) | elapsed_seconds() treated any backwards step (10:00 -> 09:59) as midnight and added 24 h. Now only a jump back of more than 12 h counts as midnight; smaller steps raise ValueError (same rule as SessionClock). | ✅ PASS |
| `test_detection_output[Person in grey hoodie standing at the gate-expected2]` | [["person", "grey", "stationary"]] | Clothing colour after 'in' ('person in grey hoodie') skipped the grey->gray normalisation, so colour searches for 'gray' missed it. Both colour paths now normalise. | ✅ PASS |
| `test_two_lookalikes_in_one_frame_are_two_objects` | {"events": 2, "tracks": 1} | Two people with the same appearance in one frame were put on the same track (appearance link). Objects seen at the same time cannot be one object; a track already present in the frame is no longer reused. | ✅ PASS |
| `test_agent_single_time_question` | {"tool": null, "has_frame_30": false} | The rule-based agent only understood time ranges; 'What happened at 23:58?' got 'could not match'. A single time now searches 5 minutes either side (midnight-safe). | ✅ PASS |

Also fixed: `Database` now closes its SQLite connection when discarded; previously connections dropped from the Streamlit cache (and in tests) leaked and raised ResourceWarning.

## Audit results by area

### 1. Telemetry generation

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_telemetry_generates_valid_records` | 32 records, all 4 zones, altitude 20-120 m, battery 0-100% | {"records": 32, "zones": ["garage", "main_gate", "parking", "restricted_zone"], "altitude_ok": true, "battery_ok": true} | ✅ PASS |
| `test_telemetry_rejects_out_of_order_times` | ValueError: a small step back in time is an ordering error, not midnight | ValueError: Timestamp 09:59:00 is earlier than the previous one; frames must be in time order. | ✅ PASS |
| `test_telemetry_midnight_step_is_forward` | [0, 20, 40] seconds across midnight | [0, 20, 40] | ✅ PASS |
| `test_telemetry_invalid_config_rejected` | all 4 invalid configs rejected | ["rejected", "rejected", "rejected", "rejected"] | ✅ PASS |

### 2. Frame processing

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_frames_load_in_order_with_ids` | 41 frames, ids 1..41, 07:58:00 to 00:09:00 | {"count": 41, "ids_sequential": true, "first": "07:58:00", "last": "00:09:00"} | ✅ PASS |
| `test_pipeline_processes_every_frame` | 41 frames processed, 41 with telemetry | {"frames_processed": 41, "with_telemetry": 41} | ✅ PASS |
| `test_missing_scenario_file_fails_cleanly` | FileNotFoundError | FileNotFoundError: FileNotFoundError | ✅ PASS |

### 3. Object detection output

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_detection_output[Blue Ford F150 pickup truck entering through the main gat…` | 'Blue Ford F150 pickup truck entering through the main gate' -> [('truck', 'blue', 'entering')] | [["truck", "blue", "entering"]] | ✅ PASS |
| `test_detection_output[Two employees walking from the parking area-expected1]` | 'Two employees walking from the parking area' -> [('person', None, 'moving'), ('person', None, 'moving')] | [["person", null, "moving"], ["person", null, "moving"]] | ✅ PASS |
| `test_detection_output[Person in grey hoodie standing at the gate-expected2]` | 'Person in grey hoodie standing at the gate' -> [('person', 'gray', 'stationary')] | [["person", "gray", "stationary"]] | ✅ PASS |
| `test_detection_output[Garage door closed, no vehicles outside-expected3]` | 'Garage door closed, no vehicles outside' -> [] | [] | ✅ PASS |
| `test_detection_record_structure` | empty frame kept: object_count 0, no_objects true | {"frame_id": 5, "object_count": 0, "no_objects": true, "detections": []} | ✅ PASS |
| `test_detection_accuracy_vs_ground_truth` | >= 95% of frames match ground truth (label + colour) | 41/41 = 100.0% | ✅ PASS |

### 4. Event extraction

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_consecutive_detections_become_one_event` | 1 event over frames [1,2,3], activity parked | {"events": 1, "frames": [1, 2, 3], "activity": "parked"} | ✅ PASS |
| `test_event_start_end_duration` | start 09:00:00, end 09:02:00, 120 s, closed absent_in_view | {"start": "09:00:00", "end": "09:02:00", "duration_s": 120, "closed": "absent_in_view"} | ✅ PASS |
| `test_entering_leaving_classified_from_observations` | car passing_through; van present (no action evidence) | ["passing_through", "present"] | ✅ PASS |

### 5. Cross-frame context

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_object_followed_across_zones` | 1 track across main_gate -> garage; first event closed by zone_change | {"tracks": 1, "zones": ["main_gate", "garage"], "first_close": "zone_change"} | ✅ PASS |
| `test_two_lookalikes_in_one_frame_are_two_objects` | 2 events on 2 different tracks (seen at the same time, cannot be one object) | {"events": 2, "tracks": 2} | ✅ PASS |
| `test_unlabelled_sightings_not_linked` | 2 tracks (no evidence they are the same person) | 2 | ✅ PASS |
| `test_context_history_available` | previous_sightings 2, previous_entries 1 | {"previous_sightings": 2, "previous_entries": 1} | ✅ PASS |

### 6. Repeated vehicle appearances

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_repeated_vehicle_alert_with_strong_identity` | one MEDIUM alert at the 2nd entry | [["MEDIUM", 2]] | ✅ PASS |
| `test_dataset_blue_truck_counts` | blue Ford F150: 9 sightings, 2 entries, 2 exits | {"sightings": 9, "entries": 2, "exits": 2} | ✅ PASS |
| `test_colour_only_repeat_is_low_with_caveat` | LOW alert that says it may be different vehicles | [["LOW", true]] | ✅ PASS |

### 7. Nighttime loitering

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_night_loitering_alert` | one HIGH alert at 23:33:00 after 180 s | [["HIGH", "23:33:00", 180]] | ✅ PASS |
| `test_daytime_standing_is_not_night_loitering` | 0 alerts in daytime | 0 | ✅ PASS |
| `test_loitering_across_midnight_is_one_event` | 1 loitering event of 180 s across midnight, 1 alert | {"events": 1, "activity": "loitering", "duration_s": 180, "alerts": 1} | ✅ PASS |

### 8. Restricted-zone access

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_restricted_entry_severity_by_hours[15:33:00-LOW]` | entry at 15:33:00 -> LOW | ["LOW"] | ✅ PASS |
| `test_restricted_entry_severity_by_hours[21:00:00-HIGH]` | entry at 21:00:00 -> HIGH | ["HIGH"] | ✅ PASS |
| `test_restricted_entry_after_loitering_is_critical` | CRITICAL, linked to loitering alert #1, dated next day | {"severity": "CRITICAL", "prior_alerts": [1], "dt": "2026-12-10T00:02:00"} | ✅ PASS |

### 9. Drone altitude alerts

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_altitude_alert_levels[45.0-expected0]` | 45.0 m -> no alert | [] | ✅ PASS |
| `test_altitude_alert_levels[15.0-expected1]` | 15.0 m -> ['HIGH'] | ["HIGH"] | ✅ PASS |
| `test_altitude_alert_levels[130.0-expected2]` | 130.0 m -> ['HIGH'] | ["HIGH"] | ✅ PASS |
| `test_altitude_alert_levels[8.0-expected3]` | 8.0 m -> ['CRITICAL'] | ["CRITICAL"] | ✅ PASS |
| `test_altitude_episode_and_rearm` | alerts at 15.0 and 12.0 only (one per unsafe episode) | [15.0, 12.0] | ✅ PASS |

### 10. Database insertion

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_full_session_inserted` | frames 41, telemetry 41, detections 35, events 25, tracks 13, alerts 5 | {"frames": 41, "telemetry": 41, "detections": 35, "events": 25, "tracks": 13, "alerts": 5} | ✅ PASS |
| `test_reinsert_is_idempotent` | same row counts after inserting the session twice | {"first": {"frames": 41, "telemetry": 41, "detections": 35, "events": 25, "tracks": 13, "alerts": 5}, "second": {"frames": 41, "telemetry": 41, "detections": 35, "events": 25, "tracks": 13, "alerts": 5}} | ✅ PASS |
| `test_every_detection_linked_to_event` | 0 detections without an event | 0 | ✅ PASS |
| `test_persistence_after_reopen` | 41 frames still present after closing and reopening | 41 | ✅ PASS |

### 11. Frame search

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_search_by_object` | truck frames [6, 7, 11, 14, 16, 17, 25, 37, 38] | [6, 7, 11, 14, 16, 17, 25, 37, 38] | ✅ PASS |
| `test_search_by_location` | restricted_zone frames [4, 18, 19, 34, 35, 36, 39] | [4, 18, 19, 34, 35, 36, 39] | ✅ PASS |
| `test_search_by_event_and_frame_id` | event 22 -> frames 27..33; frame 30 -> event [22] | {"event_22_frames": [27, 28, 29, 30, 31, 32, 33], "frame_30_events": [22]} | ✅ PASS |
| `test_search_is_injection_safe` | no results, table intact (41 frames) | {"result": [], "frames_left": 41} | ✅ PASS |

### 12. Time-based search

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_time_range_same_day` | frames [9, 10, 11] | [9, 10, 11] | ✅ PASS |
| `test_time_range_iso` | 23:59 (Dec 9), 00:00 and 00:01 (Dec 10) | ["2026-12-09T23:59:00", "2026-12-10T00:00:00", "2026-12-10T00:01:00"] | ✅ PASS |
| `test_time_range_bad_input` | ValueError for non-time input | ValueError | ✅ PASS |

### 13. AI agent retrieval

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_agent_retrieves_evidence[How many times did the blue truck appear?-get_obj…` | 'How many times did the blue truck appear?': tool get_object_tracks, answer contains ['9 events', 'entered 2x'] | {"tool": "get_object_tracks", "found": ["9 events", "entered 2x"], "mode": "fallback"} | ✅ PASS |
| `test_agent_retrieves_evidence[Show all high-priority alerts.-get_alerts-must1]` | 'Show all high-priority alerts.': tool get_alerts, answer contains ['#5 CRITICAL', '#4 CRITICAL', '#3 HIGH'] | {"tool": "get_alerts", "found": ["#5 CRITICAL", "#4 CRITICAL", "#3 HIGH"], "mode": "fallback"} | ✅ PASS |
| `test_agent_retrieves_evidence[What happened between 23:55 and 00:10?-search_fra…` | 'What happened between 23:55 and 00:10?': tool search_frames_by_time, answer contains ['15 frames'] | {"tool": "search_frames_by_time", "found": ["15 frames"], "mode": "fallback"} | ✅ PASS |
| `test_agent_retrieves_evidence[What happened near the main gate?-get_event_histo…` | 'What happened near the main gate?': tool get_event_history, answer contains ['event 22'] | {"tool": "get_event_history", "found": ["event 22"], "mode": "fallback"} | ✅ PASS |
| `test_agent_single_time_question` | searches a window around 23:58 and returns frame 30 | {"tool": "search_frames_by_time", "has_frame_30": true} | ✅ PASS |
| `test_agent_has_no_write_tools` | no tools that create/change data | {"tools": ["get_alerts", "get_event_history", "get_monitoring_summary", "get_object_tracks", "get_telemetry", "search_frames_by_object", "search_frames_by_time"], "write_tools": []} | ✅ PASS |

### 14. Duplicate alert prevention

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_ongoing_event_one_alert` | 1 loitering alert for a 10-frame stay | 1 | ✅ PASS |
| `test_one_trip_two_zones_one_vehicle_alert` | 1 night_vehicle_movement alert for one trip | 1 | ✅ PASS |
| `test_repeated_vehicle_alert_once_per_track` | 1 repeated_vehicle alert for 4 entries | 1 | ✅ PASS |
| `test_db_resave_keeps_one_alert_and_status` | still 5 alerts; alert 3 stays acknowledged | {"alerts": 5, "alert3_status": "acknowledged"} | ✅ PASS |

### 15. Midnight timestamp handling

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_session_clock_wraps_once` | [86390, 86410, 86430] | [86390, 86410, 86430] | ✅ PASS |
| `test_clock_range_wraps_past_midnight` | frames [30, 31, 32, 33, 34] in real time order | [30, 31, 32, 33, 34] | ✅ PASS |
| `test_dataset_event_dates_cross_midnight` | 2026-12-09T23:55:00 -> 2026-12-10T00:01:00, 360 s | {"start": "2026-12-09T23:55:00", "end": "2026-12-10T00:01:00", "duration_s": 360} | ✅ PASS |
| `test_alert_times_ordered_across_midnight` | alert datetimes strictly increasing, last ones dated Dec 10 | ["2026-12-09T15:32:00", "2026-12-09T15:33:00", "2026-12-09T23:58:00", "2026-12-10T00:02:00", "2026-12-10T00:05:00"] | ✅ PASS |

### E2E. Simulated surveillance session

| Test | Expected result | Actual result | Status |
|---|---|---|---|
| `test_end_to_end_session` | 41 frames stored; 16 night frames; 9 truck frames; HIGH+ alerts [5,4,3]; 5/5 questions answered from tools; acknowledging #4 leaves [5,3] | {"stored": {"frames": 41, "telemetry": 41, "detections": 35, "events": 25, "tracks": 13, "alerts": 5}, "night_frames": 16, "truck_frames": 9, "active_high": [5, 4, 3], "agent_answers": 5, "summary_timeline_items": 18, "active_high_after_ack": [5, 3]} | ✅ PASS |

The end-to-end session's agent answers and summary are in [`e2e_session_transcript.md`](e2e_session_transcript.md), written by that test during this run.

## Full suite

Tests outside the audit file check one behaviour each; their expected result is the assertion in the test, and the actual result is either 'assertions held' or pytest's failure message.

| File | Test | Status | Actual result |
|---|---|---|---|
| tests/test_agent.py | `test_tool_search_by_object` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_tool_search_by_time_across_midnight` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_tool_event_history_filters` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_tool_object_tracks` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_tool_alerts` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_tool_telemetry` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_tool_summary` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_bad_tool_calls_return_errors_not_crashes` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_only_read_only_tools_exist` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_missing_key_uses_fallback_with_warning` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_answers_example_questions[How many times did the blue truck appear?-must_in…` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_answers_example_questions[What happened near the main gate?-must_include1-g…` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_answers_example_questions[Were there suspicious activities during nighttime…` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_answers_example_questions[Show all high-priority alerts.-must_include3-get_…` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_answers_example_questions[What happened between 23:55 and 00:10?-must_inclu…` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_answers_example_questions[Summarize today's surveillance.-must_include5-get…` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_answers_example_questions[What is the drone battery level?-must_include6-ge…` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_high_priority_excludes_low_and_medium` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_unknown_question_says_so` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_fallback_object_not_present` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_llm_answers_from_tool_evidence` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_llm_invented_times_and_frames_are_flagged` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_llm_must_retrieve_evidence_first` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_llm_refusing_tools_falls_back` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_llm_api_failure_falls_back` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_llm_cannot_create_alerts` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_conversation_history_kept_for_follow_ups` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_history_is_capped` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_summary_fallback_is_one_factual_sentence` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_summary_llm_used_when_valid` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_summary_llm_rejected_if_invented_time` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_summary_llm_failure_falls_back` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_agent_needs_a_session` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_client_missing_key_raises` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_client_unknown_provider_needs_base_url` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_client_parses_tool_calls` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_client_retries_server_errors_then_succeeds` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_client_does_not_retry_auth_errors` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_client_network_error` | ✅ PASS | assertions held |
| tests/test_agent.py | `test_client_unexpected_response` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_quiet_patrol_raises_nothing` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_daytime_person_at_gate_is_not_loitering_alert` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_single_vehicle_entry_and_parked_vehicle_raise_nothing` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_safe_altitude_and_good_battery_raise_nothing` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_night_loitering_fires_once_with_explanation` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_loitering_needs_enough_time_and_frames` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_restricted_entry_after_hours_is_high` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_restricted_entry_in_work_hours_is_low` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_repeated_vehicle_with_stated_identity_is_medium` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_repeated_vehicle_colour_only_is_low_with_caveat` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_unidentified_vehicles_never_counted_as_repeat` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_night_vehicle_movement_alone_is_high` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_loiterer_entering_restricted_zone_is_critical` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_vehicle_leaving_after_intrusion_is_critical_and_not_duplicated` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_critically_low_altitude` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_altitude_episode_alerts_once_and_rearms` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_altitude_escalates_within_episode` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_battery_warning_then_critical_then_rearm_after_recharge` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_thresholds_are_configurable` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_rules_can_be_disabled` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_severity_is_configurable` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_engine_does_not_mutate_config` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_every_alert_has_required_fields_and_valid_severity` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_people_described_by_clothing_not_bare_colour` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_dataset_alerts_match_story` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_dataset_morning_and_evening_are_quiet` | ✅ PASS | assertions held |
| tests/test_alerts.py | `test_dataset_is_deterministic` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_overview_kpis_come_from_database` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_overview_updates_after_acknowledging` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_empty_state_without_session` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_live_controls_step_and_reset` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_live_start_and_pause` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_live_shows_frame_detections_and_alert` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_timeline_lists_all_events_and_filters` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_timeline_night_filter` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_alerts_page_shows_rule_engine_alerts` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_alerts_acknowledge_button_updates_database` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_alerts_severity_filter` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_explorer_search_by_object_and_colour` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_explorer_time_range_across_midnight` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_explorer_bad_time_shows_error` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_explorer_location_text_and_frame_id` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_assistant_answers_with_evidence` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_assistant_suggestion_button_and_clear` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_assistant_session_summary_button` | ✅ PASS | assertions held |
| tests/test_dashboard.py | `test_full_app_starts_with_navigation` | ✅ PASS | assertions held |
| tests/test_database.py | `test_all_tables_and_indexes_exist` | ✅ PASS | assertions held |
| tests/test_database.py | `test_index_used_for_object_search` | ✅ PASS | assertions held |
| tests/test_database.py | `test_data_survives_restart` | ✅ PASS | assertions held |
| tests/test_database.py | `test_outdated_schema_is_rebuilt` | ✅ PASS | assertions held |
| tests/test_database.py | `test_save_frame_twice_updates_not_duplicates` | ✅ PASS | assertions held |
| tests/test_database.py | `test_save_detections_replaces_frame_set` | ✅ PASS | assertions held |
| tests/test_database.py | `test_save_alert_upsert_keeps_status` | ✅ PASS | assertions held |
| tests/test_database.py | `test_rerunning_scenario_is_idempotent` | ✅ PASS | assertions held |
| tests/test_database.py | `test_failed_transaction_rolls_back` | ✅ PASS | assertions held |
| tests/test_database.py | `test_sessions_are_isolated_and_deletable` | ✅ PASS | assertions held |
| tests/test_database.py | `test_get_frame_by_id_has_everything` | ✅ PASS | assertions held |
| tests/test_database.py | `test_get_missing_frame_returns_none` | ✅ PASS | assertions held |
| tests/test_database.py | `test_frames_by_object` | ✅ PASS | assertions held |
| tests/test_database.py | `test_frames_by_clock_time` | ✅ PASS | assertions held |
| tests/test_database.py | `test_frames_by_clock_time_across_midnight` | ✅ PASS | assertions held |
| tests/test_database.py | `test_frames_by_iso_datetime` | ✅ PASS | assertions held |
| tests/test_database.py | `test_bad_time_range_rejected` | ✅ PASS | assertions held |
| tests/test_database.py | `test_frames_by_location` | ✅ PASS | assertions held |
| tests/test_database.py | `test_frames_by_event` | ✅ PASS | assertions held |
| tests/test_database.py | `test_text_search` | ✅ PASS | assertions held |
| tests/test_database.py | `test_event_history_for_track` | ✅ PASS | assertions held |
| tests/test_database.py | `test_event_history_filters` | ✅ PASS | assertions held |
| tests/test_database.py | `test_active_alerts_sorted_by_severity` | ✅ PASS | assertions held |
| tests/test_database.py | `test_acknowledged_alerts_leave_active_list` | ✅ PASS | assertions held |
| tests/test_database.py | `test_inputs_are_parameterised[truck' OR '1'='1]` | ✅ PASS | assertions held |
| tests/test_database.py | `test_inputs_are_parameterised[x'; DROP TABLE frames; --]` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_at_least_30_frames` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_frame_ids_unique_and_sequential` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_every_frame_has_required_fields` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_loads_through_video_source` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_datetimes_strictly_increasing` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_ts_matches_datetime` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_time_of_day_label_correct` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_every_scenario_type_present[empty]` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_every_scenario_type_present[people_enter]` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_every_scenario_type_present[people_leave]` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_every_scenario_type_present[gate_person]` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_every_scenario_type_present[vehicle_enter]` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_every_scenario_type_present[vehicle_leave]` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_every_scenario_type_present[restricted_activity]` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_day_and_night_activity_present` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_blue_truck_appears_multiple_times_across_missions` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_people_seen_at_main_gate` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_restricted_activity_happens_in_restricted_zone` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_event_crosses_midnight` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_person_loiters_at_gate_on_both_sides_of_midnight` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_description_mentions_location` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_description_mentions_object_colours` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_empty_frames_have_no_objects` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_object_counts_reasonable` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_telemetry_matches_frame_time_and_location` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_telemetry_values_valid` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_battery_recharges_between_missions` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_rebuild_matches_committed_file` | ✅ PASS | assertions held |
| tests/test_dataset.py | `test_build_is_deterministic` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_labels_counts_and_colours[Silver sedan leaving the parking area-expected0]` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_labels_counts_and_colours[White delivery van entering the parking area-expected1]` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_labels_counts_and_colours[Person in black hoodie standing near the main gate-expecte…` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_labels_counts_and_colours[Maintenance worker in yellow hi-vis vest inspecting the fe…` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_labels_counts_and_colours[Two employees walking from the parking area to the office-…` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_labels_counts_and_colours[Blue Ford F150 pickup truck entering through the main gate…` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_labels_counts_and_colours[Blue Ford F150 parking at the garage, driver stepping out-…` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_empty_scenes_give_no_detections[Main gate closed, property empty at dawn]` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_empty_scenes_give_no_detections[Garage door closed, no vehicles outside the garage]` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_empty_scenes_give_no_detections[Restricted zone clear, storage shed door left open]` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_empty_scenes_give_no_detections[]` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_negation_is_respected` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_make_model_only_when_stated_in_text` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_no_identity_claims_for_people` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_simulated_mode_has_no_bbox_and_full_confidence` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_accuracy_against_ground_truth` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_structured_output_for_whole_scenario` | ✅ PASS | assertions held |
| tests/test_detection_simulated.py | `test_record_keeps_frame_with_no_objects` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_labels_confidence_and_bbox_extracted` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_no_make_model_or_identity_in_yolo_output` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_irrelevant_classes_filtered` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_frame_with_no_objects` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_model_error_is_contained` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_frame_without_image_rejected` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_colour_estimate[bgr0-blue]` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_colour_estimate[bgr1-red]` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_colour_estimate[bgr2-black]` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_colour_estimate[bgr3-white]` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_colour_estimate[bgr4-green]` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_colour_estimate_empty_box` | ✅ PASS | assertions held |
| tests/test_detection_yolo.py | `test_real_yolo_on_video` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_consecutive_detections_form_one_event` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_night_person_at_gate_is_one_loitering_event` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_short_stay_is_not_loitering` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_two_unlabelled_people_stay_two_events` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_activity_needs_observed_evidence[actions0-entering]` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_activity_needs_observed_evidence[actions1-leaving]` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_activity_needs_observed_evidence[actions2-passing_through]` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_activity_needs_observed_evidence[actions3-moving]` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_activity_needs_observed_evidence[actions4-present]` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_absent_while_drone_watches_zone_closes_event` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_event_stays_open_while_drone_looks_elsewhere` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_gap_timeout_closes_event` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_zone_change_closes_and_reopens_on_same_track` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_finalize_closes_everything` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_stated_make_model_links_separate_visits` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_label_only_sightings_never_linked` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_colour_only_link_is_flagged_as_appearance` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_one_trip_seen_in_two_zones_counts_one_exit` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_context_for_reports_history` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_event_across_midnight` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_gap_timeout_across_midnight` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_session_clock_wraps_and_rejects_out_of_order` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_daytime_event_labelled_day` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_event_uses_telemetry_zone_and_drone_state` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_motion_from_boxes` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_tracker_id_used_as_identity_in_video_mode` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_dataset_has_exactly_one_loitering_event` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_dataset_blue_truck_history` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_dataset_intruder_linked_from_gate_to_restricted_zone` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_dataset_no_frame_counted_twice_for_same_track` | ✅ PASS | assertions held |
| tests/test_events_context.py | `test_dataset_all_events_closed` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_destination_is_not_a_detection` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_detection_accuracy_is_now_complete` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_iou` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_tracker_keeps_id_for_overlapping_boxes` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_video_session_uses_one_zone_daytime_and_tracks` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_video_rejects_unknown_zone` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_activity_log_matches_assignment_format` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_one_sentence_summary` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_llm_one_liner_rejected_when_invented` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_follow_up_uses_previous_object` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_show_object_events` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_long_question_rejected` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_tool_database_error_is_contained` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_summary_tool_has_no_per_frame_queries` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_fresh_deploy_autoloads_sample` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_page_error_is_contained` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_show_image_refuses_files_outside_project` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_upload_saved_with_safe_name` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_single_missed_detection_does_not_split_loitering` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_two_missed_frames_in_view_close_the_event` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_restricted_reentry_not_duplicated` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_reentry_after_window_alerts_again` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_unidentified_reentry_deduplicated_by_label_and_place` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_escalation_is_not_suppressed_as_duplicate` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_vehicle_in_restricted_zone_alerts` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_telemetry_half_range_rejected` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_frame_runs_full_pipeline` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_uses_context_from_earlier_frames` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_chain_and_rebuild_leave_no_stale_rows` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_validation[args0-Describe]` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_validation[args1-under 300]` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_validation[args2-Unknown zone]` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_validation[args3-earlier than the previous frame]` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_validation[args4-HH:MM:SS]` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_validation[args5-mentions restricted zone]` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_rejected_for_video_sessions` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_reload_sample_button_works` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_inject_form_in_dashboard` | ✅ PASS | assertions held |
| tests/test_review_fixes.py | `test_assistant_rate_limit` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.models]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.logger]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.video_processor]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.telemetry]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.detection]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.events]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.context]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.alerts]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.database]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.llm_client]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.agent]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_module_imports[modules.pipeline]` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_database_schema_created` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_sample_scenario_loads` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_missing_scenario_raises` | ✅ PASS | assertions held |
| tests/test_setup.py | `test_unknown_detection_mode_raises` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_period_and_missions` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_objects_section` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_vehicle_appearances` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_trip_times_match_counts` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_human_activities_without_identification` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_locations_ranked_by_risk` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_suspicious_events_have_reasons_and_frames` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_alerts_section_comes_from_rule_engine` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_telemetry_observations` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_timeline_is_chronological_across_midnight` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_timeline_includes_every_alert_and_key_events` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_timeline_skips_routine_parked_events` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_deterministic_summary_covers_key_facts` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_summary_is_not_frame_concatenation` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_llm_summary_used_when_it_matches_facts` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_llm_summary_rejected_when_not_supported[A burglary happened at 03:15.]` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_llm_summary_rejected_when_not_supported[The drone indexed 412 frames and saw 17 truc…` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_llm_summary_rejected_when_not_supported[]` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_llm_failure_keeps_deterministic_summary` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_needs_a_session` | ✅ PASS | assertions held |
| tests/test_summary.py | `test_markdown_has_all_sections` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_generates_at_least_30_records` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_all_fields_present_and_typed` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_all_monitoring_locations_visited` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_position_stays_near_property` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_same_seed_gives_same_output` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_speed_jumps_when_changing_zone` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_timestamps_start_at_config_and_step_by_interval` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_timestamps_wrap_past_midnight` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_parse_and_format_roundtrip` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_bad_timestamp_rejected[25:00:00]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_bad_timestamp_rejected[12:00]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_bad_timestamp_rejected[noon]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_bad_timestamp_rejected[]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_altitude_within_safe_range` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_battery_within_bounds_and_never_increases` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_battery_never_negative_on_long_flight` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_invalid_config_rejected[kwargs0]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_invalid_config_rejected[kwargs1]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_invalid_config_rejected[kwargs2]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_invalid_config_rejected[kwargs3]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_invalid_config_rejected[kwargs4]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_invalid_config_rejected[kwargs5]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_one_telemetry_record_per_frame_with_matching_ts` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_frame_descriptions_match_telemetry_zone` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_get_by_timestamp_after_generation` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_empty_frames_rejected` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_zone_override_is_followed` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_bad_zone_override_rejected[zones0]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_bad_zone_override_rejected[zones1]` | ✅ PASS | assertions held |
| tests/test_telemetry.py | `test_long_gap_starts_new_mission_with_full_battery` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_extracts_one_frame_per_interval` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_interval_is_configurable` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_frame_ids_timestamps_and_images` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_max_frames_limit` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_saves_frame_images` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_missing_video_raises` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_unreadable_video_raises` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_bad_settings_rejected[kwargs0]` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_bad_settings_rejected[kwargs1]` | ✅ PASS | assertions held |
| tests/test_video_processing.py | `test_bad_settings_rejected[kwargs2]` | ✅ PASS | assertions held |
