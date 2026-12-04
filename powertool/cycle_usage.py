"""Weekly totals and source-timed 5h slices, without changing account summaries."""
from dataclasses import asdict

from .quota_model import Usage, cost_usage, normalize_rate_windows, service_tier_multiplier


def usage_total(tokens):
    usage = Usage()
    for item in tokens:
        usage.add(item[4][0])
    result = asdict(usage)
    result['total_tokens'] = usage.input_tokens + usage.output_tokens
    return result


def usage_pricing(tokens, unpriced=(), overrides=None):
    """Keep recorded costs; estimate unknown modes at the dated Standard price."""
    costs, assumed_costs = [], []
    assumed_tokens = 0
    missing_models = set()
    for item in tokens:
        usage, cost, model, tier = item[4][:4]
        if model in unpriced:
            missing_models.add(model)
            continue
        if cost is None:
            unknown_mode = service_tier_multiplier(model, tier) is None
            try:
                cost = cost_usage(usage, model, overrides or {},
                                  'default' if unknown_mode else tier, item[3]).total_usd
            except ValueError:
                missing_models.add(model)
                continue
            if unknown_mode:
                assumed_costs.append(cost)
                assumed_tokens += usage.input_tokens + usage.output_tokens
        costs.append(cost)
    return {'api_equivalent_usd': None if missing_models else sum(costs),
            'standard_estimated_records': len(assumed_costs),
            'standard_estimated_tokens': assumed_tokens,
            'standard_estimated_api_equivalent_usd': sum(assumed_costs),
            'unpriced_models': sorted(missing_models)}


def model_totals(tokens):
    return {model: {**usage_total([item for item in tokens if item[4][2] == model]),
                    'price_versions': sorted({item[4][4] for item in tokens if item[4][2] == model and len(item[4]) > 4})}
            for model in sorted({item[4][2] for item in tokens})}


def build_cycle_rows(timeline, alias, events, five_rows, unpriced, overrides=None):
    from .analyze_usage import (calibrate_window, effective_account_events,
                               group_quota_windows, parse_timestamp)

    ordered = sorted((item for item in timeline if item[2] == alias), key=lambda item: (item[0], item[1]))
    weeks = group_quota_windows(ordered, window_minutes=10080)
    login_events = effective_account_events(events)
    switch_times = [event.timestamp for event in login_events]
    # Match the existing latest-start rule for overlapping short windows.
    fives = sorted(five_rows, key=lambda row: (row['window_start'], row['window_end']))

    def estimate(week, quotas, tokens):
        if not quotas or not tokens:
            return None
        result = calibrate_window(week, quotas, tokens, alias, login_events, switch_times,
                                  unpriced, window_minutes=10080)[0]
        result['latest_reset_at'] = normalize_rate_windows(quotas[-1][4].get('rate_limits'))[1][1]
        return result

    result = []
    for index, week in enumerate(weeks):
        end = min(week['end'], weeks[index + 1]['start']) if index + 1 < len(weeks) else week['end']
        quotas = [item for item in week['quotas'] if item[0] < end]
        if not quotas:
            continue
        tokens = [item for item in ordered if item[1] == 0 and week['start'] <= item[0] < end]
        if not tokens:
            continue
        weekly_estimate = estimate(week, quotas, tokens)
        slices = []
        assigned = set()
        for fi, five in enumerate(fives):
            five_end = min(five['window_end'], fives[fi + 1]['window_start']) if fi + 1 < len(fives) else five['window_end']
            start, stop = max(week['start'], five['window_start']), min(end, five_end)
            if stop <= start:
                continue
            picked = [(ti, item) for ti, item in enumerate(tokens) if start <= item[0] < stop]
            if not picked:
                continue
            assigned.update(ti for ti, _ in picked)
            selected = [item for _, item in picked]
            # Estimate 7d capacity using observations available at this short
            # window's original observation time, never a later week's result.
            observed = parse_timestamp(five.get('quota_observed_at'))
            cutoff = min(stop, observed) if observed is not None else stop
            prefix_quotas = [item for item in quotas if item[0] <= cutoff]
            prefix_tokens = [item for item in tokens if item[0] <= cutoff]
            seven = estimate(week, prefix_quotas, prefix_tokens)
            slices.append({
                'window_end': five['window_end'],
                'used_percent_5h': five.get('used_percent_5h'),
                'usage': usage_total(selected), **usage_pricing(selected, unpriced, overrides),
                'model_usage': model_totals(selected),
                'five_hour_estimate': five.get('five_hour_estimate'),
                'seven_day_estimate': seven,
                'split_at_week_boundary': start > five['window_start'] or stop < five_end,
                'unassigned': False,
            })
        unassigned = [item for ti, item in enumerate(tokens) if ti not in assigned]
        if unassigned:
            slices.append({'window_end': None, 'used_percent_5h': None,
                           'usage': usage_total(unassigned), **usage_pricing(unassigned, unpriced, overrides),
                           'model_usage': model_totals(unassigned),
                           'five_hour_estimate': None, 'seven_day_estimate': None,
                           'unassigned': True, 'split_at_week_boundary': False})
        reset_at = normalize_rate_windows(quotas[-1][4].get('rate_limits'))[1][1]
        result.append({'window_start': reset_at - 10080 * 60, 'window_end': reset_at,
                       'effective_end': end, 'usage': usage_total(tokens),
                       'usage_first_at': tokens[0][3], 'usage_last_at': tokens[-1][3],
                       **usage_pricing(tokens, unpriced, overrides), 'seven_day_estimate': weekly_estimate,
                       'quota_observed_at': quotas[-1][3], 'five_hour_rows': slices})
    return result
