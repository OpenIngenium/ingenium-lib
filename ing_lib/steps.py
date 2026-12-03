'''
This library contains a set of functions and classes to assist in the creation of Ingenium steps.


Authors:
    * Chris Swan 
    * Hongman Kim 
'''
#################################################### Imports ####################################################

from collections import OrderedDict
from collections.abc import Iterator
from copy import deepcopy
import traceback
from datetime import datetime, timedelta, timezone
from enum import Enum
import json
import os
import sys
import time
from ing_lib.logs import get_logger
logger = get_logger(__name__)

#################################################### Classes ####################################################

class BitMaskError(Exception):
    '''
    Error in applying a bit mask.
    '''
    pass

class InputError(Exception):
    """
    Error with inputs provided
    """
    pass

class ReturnOn(str, Enum):
    ANY = 'ANY'
    ALL = 'ALL'

#################################################### Constants ####################################################
# The amount of time in seconds the library will query after the query window
_TELEMETRY_QUERY_MARGIN = 5

# Day-of-year time formats used by Ingenium TIME inputs (e.g. 2026-272T18:49:45)
_DOY_TIME_FORMATS = ('%Y-%jT%H:%M:%S.%f', '%Y-%jT%H:%M:%S')

# The fixed base structure of the Ingenium input/output 'states' section
_STATES_BASE_KEYS = ('variables', 'channel_variables',
                     'manual_input_variables', 'mil_1553_variables')

# Seconds slept between polls inside verify_wait_telemetry (the first poll is
# immediate). Steps needing a different cadence can adjust this module
# constant before iterating.
TELEMETRY_POLL_INTERVAL = 1.0

# matplotlib tab10 palette (hex; no matplotlib dependency) used when assigning
# colors to series built for series.json output
SERIES_COLOR_PALETTE = [
    '#1f77b4', '#ff7f0e', '#2ca02c', '#d62728', '#9467bd',
    '#8c564b', '#e377c2', '#7f7f7f', '#bcbd22', '#17becf',
]

#################################################### Functions ####################################################

def apply_bit_mask(input_value, bit_mask, bit_op):
    """
    This function will apply a bit_mask to a specified value (either AND or OR)
    Parameters
    ----------
    input_value: int
        Integer value to apply the bitmask to
    bit_mask: str
        Either binary (0b1100101), hex (0x23A3) or decimal (43) bitmask
    bit_op: str
        Either AND or OR
    Returns
    -------
    output_value: int
        Will either return the resulting bitmask'd value or False if the operation fails
    """

    # Make sure the input_value is an integer
    try:
        value = int(input_value)
    except ValueError:
        msg = f'Apply bitmask attempted on non-integer value: {input_value}'
        logger.error(msg)
        logger.error(traceback.format_exc())
        raise BitMaskError(msg)

    # If 0b/0B is in the start of the bitmask - it is binary
    if str(bit_mask)[:2].lower() == '0b':
        try:
            mask = int(bit_mask[2:], 2)
        except ValueError:
            msg = f'Unable to interpret bit_mask: {bit_mask}, input: {input_value}, bit_op: {bit_op}'
            logger.error(msg)
            logger.error(traceback.format_exc())
            raise BitMaskError(msg)

    # If 0x/0X is in the start of the bitmask - it is hex
    elif str(bit_mask)[:2].lower() == '0x':
        try:
            mask = int(bit_mask[2:], 16)
        except ValueError:
            msg = f'Unable to interpret bit_mask: {bit_mask}, input: {input_value}, bit_op: {bit_op}'
            logger.error(msg)
            logger.error(traceback.format_exc())
            raise BitMaskError(msg)
    # Otherwise it is decimal
    else:
        try:
            mask = int(bit_mask)
        except ValueError:
            msg = f'Unable to interpret bit_mask: {bit_mask}, input: {input_value}, bit_op: {bit_op}'
            logger.error(msg)
            logger.error(traceback.format_exc())
            raise BitMaskError(msg)

    # Now apply the bit mask to the value
    if bit_op == 'AND':
        output_value = value & mask
    elif bit_op == 'OR':
        output_value = value | mask
    else:
        msg = f"Non-supported bit_mask operation requested: {bit_op}, input: {input_value}, bit_mask: {bit_op}"
        logger.error(msg)
        raise BitMaskError(msg)

    logger.info(f'Applied bit-mask: {bit_mask}, bit-op: {bit_op} to input value: {input_value} which returns output value: {output_value}')
    # And return it
    return int(output_value)


def translate_verification_conditions(verification_conditions: str) -> dict:
    """
    Translate Ingenium's comma-delimited verification condition into a telemetry
    prediction dictionary.

    Ingenium supplies verification conditions as a four-field string. The
    condition is at index 0, single-value conditions use index 1, and range
    conditions use indexes 2 and 3. Unused values are commonly represented by
    empty strings.

    Parameters
    ----------
    verification_conditions: str
        Ingenium verification condition in the form
        ``condition,value,lower_bound,upper_bound``.

    Returns
    -------
    dict
        A dictionary containing ``verification_condition`` and
        ``verification_values``, suitable for use in a telemetry prediction.

    Raises
    ------
    InputError
        If the input is not a four-field string or contains invalid values.
    """
    if not isinstance(verification_conditions, str):
        raise InputError('verification_conditions must be a comma-delimited string.')

    verification_conditions = [value.strip() for value in verification_conditions.split(',')]
    if len(verification_conditions) != 4 or not verification_conditions[0]:
        raise InputError(
            'verification_conditions must contain four comma-delimited fields.'
        )

    condition = verification_conditions[0]
    if condition in ['RECORD', 'NOT_PRESENT']:
        values = []
    elif condition in ['GREATER_THAN', 'GREATER_THAN_OR_EQUAL', 'LESS_THAN',
                       'LESS_THAN_OR_EQUAL', 'EQUAL', 'NOT_EQUAL', 'CONTAINS']:
        values = verification_conditions[1:2]
    elif condition in ['INCLUSIVE_RANGE', 'EXCLUSIVE_RANGE']:
        values = verification_conditions[2:4]
    else:
        raise InputError(f'Unknown Verification Condition: {condition}')

    expected_values = {
        'RECORD': 0,
        'NOT_PRESENT': 0,
        'GREATER_THAN': 1,
        'GREATER_THAN_OR_EQUAL': 1,
        'LESS_THAN': 1,
        'LESS_THAN_OR_EQUAL': 1,
        'EQUAL': 1,
        'NOT_EQUAL': 1,
        'CONTAINS': 1,
        'INCLUSIVE_RANGE': 2,
        'EXCLUSIVE_RANGE': 2,
    }[condition]
    if len(values) != expected_values or any(value in (None, '') for value in values):
        raise InputError(
            f'Verification condition: {condition} has invalid verification values: {values}'
        )

    return {
        'verification_condition': condition,
        'verification_values': values,
    }


def check_telemetry_query(query: list) -> None:
    """
    This function checks the provided telemetry query to ensure it is well formed

    Parameters
    ----------
    query: dict
        This is dictionary indexed by channel id with the provide

        Example:
                        [{'telem_uuid' : 'CMD-1234',
                        'verify_wait' : 'WAIT',
                        'dn_eu': 'DN',
                        'verification_condition': 'GREATER_THAN',
                        'verification_values': ['12'],
                        'prior_value': 7,
                        'bit_mask': '0x13240123',
                        'bit_op': 'AND'}]
    Returns
    -------

    """

    for predict in query:

        # Check the Verification Condition and Verification Values

        # If the verification values are left empty - set to
        if predict['verification_condition'] in ['RECORD', 'NOT_PRESENT']:
            if len(predict.get('verification_values')) != 0:
                msg = f'Verification condition: {predict["verification_condition"]} requires no verification values. (Provided: {predict.get("verification_values")}'
                logger.error(msg)
                raise InputError(msg)
        elif predict['verification_condition'] in ['GREATER_THAN', 'GREATER_THAN_OR_EQUAL', 'LESS_THAN',
                                                   'LESS_THAN_OR_EQUAL', 'EQUAL', 'NOT_EQUAL', 'CONTAINS']:
            if len(predict.get('verification_values')) != 1:
                msg = f'Verification condition: {predict["verification_condition"]} requires one verification value. (Provided: {predict.get("verification_values")}'
                logger.error(msg)
                raise InputError(msg)
        elif predict['verification_condition'] in ['INCLUSIVE_RANGE', 'EXCLUSIVE_RANGE']:
            if len(predict.get('verification_values')) != 2:
                msg = f'Verification condition: {predict["verification_condition"]} requires two verification values. (Provided: {predict.get("verification_values")}'
                logger.error(msg)
                raise InputError(msg)
        else:
            msg = f'Unknown Verification Condition: {predict["verification_condition"]}'
            logger.error(msg)
            raise InputError(msg)

        # Check DN vs. EU
        if predict['dn_eu'] not in ['DN', 'EU']:
            msg = f'Invalid DN_EU value ({predict.get("dn_eu")}. Allowable values: DN or EU.'
            logger.error(msg)
            raise InputError(msg)

        # Check Wait vs. Verify
        if predict['verify_wait'] not in ['WAIT', 'VERIFY']:
            msg = f'Invalid verify_wait value ({predict.get("verify_wait")}. Allowable values: WAIT or VERIFY.'
            logger.error(msg)
            raise InputError(msg)

        bit_mask = predict.get('bit_mask')
        has_bit_mask = bit_mask not in [None, 'None']

        # If there is bit mask operation ensure a mask is provided and the verification values are numeric
        if predict.get('bit_op'):
            # Confirm correct types of bit operations
            if predict['bit_op'] not in ['AND', 'OR']:
                msg = f'Invalid bit_op value {predict["bit_op"]}. Allowable values: AND, OR.'
                logger.error(msg)
                raise InputError(msg)
            # Ensure that if a bit operation is present a mask is present
            if not has_bit_mask:
                msg = f'Predicts with a bit operation require a bit mask.'
                logger.error(msg)
                raise InputError(msg)
            # Check that if a bit operation is being performed the verification values are numeric
            for verification_value in predict.get('verification_values'):
                if not confirm_numeric(verification_value):
                    msg = f'Predict {verification_value} is not numeric and can not be used with bitmask operations.'
                    logger.error(msg)
                    raise InputError(msg)

        if has_bit_mask and not predict.get('bit_op'):
            msg = f'A bit mask f{bit_mask} without a bit operation is invalid.'
            logger.error(msg)
            raise InputError(msg)

        # If there is a prior value
        if predict.get('prior_value') is not None:

            # Confirm that the prior value is numeric
            if not confirm_numeric(predict.get('prior_value')):
                msg = f'Prior Value: {predict.get("prior_value")} is not numeric and can not be used.'
                logger.error(msg)
                raise InputError(msg)

            # And the verification values are numeric
            for verification_value in predict.get('verification_values'):
                if not confirm_numeric(verification_value):
                    msg = f'Predict {verification_value} is not numeric and can not be used with a prior value.'
                    logger.error(msg)
                    raise InputError(msg)


def confirm_numeric(value):
    """
    This function determines if a value is numeric (can be typecast to float)

    Parameters
    ----------
    value
        A variable of unknown type

    Returns
    -------
    True if numeric, False if not
    """
    try:
        float(value)
        return True
    except (ValueError, TypeError):
        return False


def coerce_numeric(value):
    """
    Coerce a value to float when it is numeric; otherwise return it unchanged.

    Parameters
    ----------
    value
        A variable of unknown type

    Returns
    -------
    float(value) if numeric, else value
    """
    try:
        return float(value)
    except (ValueError, TypeError):
        return value


def _parse_doy_time(value):
    """
    Parse a DOY-format time string ('YYYY-DDDTHH:MM:SS[.fff]') to an aware
    UTC datetime.

    Parameters
    ----------
    value: str
        DOY-format time string (e.g. '2026-272T18:49:45')

    Returns
    -------
    datetime
        Aware UTC datetime

    Raises
    ------
    InputError
        If the value cannot be parsed as a DOY-format time
    """
    for fmt in _DOY_TIME_FORMATS:
        try:
            return datetime.strptime(str(value), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise InputError(
        f"Unable to parse time: {value!r} - expected DOY format (e.g. 2026-272T18:49:45)"
    )


def resolve_time_window(start_time=None, end_time=None, timeout=None):
    """
    Resolve a (start, end) UTC datetime pair from exactly two of
    start_time / end_time / timeout.

    Parameters
    ----------
    start_time: str
        Window start as a DOY-format string ('YYYY-DDDTHH:MM:SS[.fff]'), UTC
    end_time: str
        Window end as a DOY-format string ('YYYY-DDDTHH:MM:SS[.fff]'), UTC
    timeout: int
        Window duration in seconds, applied as:
            start_time + timeout -> end_time
            end_time   - timeout -> start_time

    Returns
    -------
    (query_start, query_end): tuple of datetime
        The resolved window bounds as aware UTC datetimes

    Raises
    ------
    InputError
        If other than exactly two of the three arguments are provided (None
        and '' count as not provided), if a time string is not in DOY
        format, if timeout is not an int number of seconds, or if the
        resolved start is not before the end.
    """
    provided = {name: value for name, value in
                (('start_time', start_time), ('end_time', end_time), ('timeout', timeout))
                if value is not None and value != ''}

    if len(provided) != 2:
        given = ', '.join(f'{name}={value!r}' for name, value in provided.items()) or 'none'
        raise InputError(
            f'resolve_time_window requires exactly two of start_time/end_time/timeout '
            f'(received: {given})'
        )

    if 'timeout' in provided:
        try:
            timeout = int(provided['timeout'])
        except (TypeError, ValueError) as e:
            raise InputError(
                f'timeout must be an int number of seconds: {provided["timeout"]!r}'
            ) from e

    query_start = _parse_doy_time(provided['start_time']) if 'start_time' in provided else None
    query_end = _parse_doy_time(provided['end_time']) if 'end_time' in provided else None

    if query_start is None:
        query_start = query_end - timedelta(seconds=timeout)
    elif query_end is None:
        query_end = query_start + timedelta(seconds=timeout)

    if not query_start < query_end:
        raise InputError(
            f'resolved start_time: {query_start} must be before end_time: {query_end}'
        )

    return query_start, query_end


def verify_wait_telemetry(query: list, telemetry_query_func: callable, start_time: datetime = None, timeout: int = 60, lookback: int = 0) -> Iterator[dict]:
    """
    This function will query for telemetry and compare vs. a predict
    Parameters
    ----------
    query: list
        List of dictionaries 
        Example:
            [           {'telem_uuid': 'CMD-1234',
                        'verify_wait' : 'WAIT',
                        'dn_eu': 'DN',
                        'verification_condition': 'GREATER_THAN',
                        'verification_values': ['12'],
                        'prior_value': 7,
                        'bit_mask': '0x13240123',
                        'bit_op': 'AND'},
             
                        {'telem_uuid': 'CMD-6789',
                        'verify_wait': 'VERIFY',
                         'dn_eu': 'EU',
                         'verification_condition': 'RECORD'}
            ]
    telemetry_query_func: callable
        A function that queries for telemetry data.
        Use functools.partial to pass any other required arguments to your query function (e.g. session_id).
    start_time: datetime object
        The start time of the query (use now if not provided)
    timeout: int
        How much time to look for the channels, from the start_time, before giving up (default 60)
    lookback: int
        How much time to "look back" from the start_time for the channel (default 0)
    Yields
    ------
    results: dict
        Independent deep-copied snapshots after each evaluated poll, including
        unchanged polls and the terminal poll. Each snapshot contains:
        query_matches_predict: True only when all prediction statuses are PASS.
        predict_results: Evaluated predictions in query order.
        telemetry: Latest provider histories indexed by telemetry UUID.
        query_complete: True when all predictions are terminal, not necessarily PASS.
        query_timeout: Whether the post-poll timeout check reached the deadline.
        predict_complete: Terminal flags aligned with predict_results and query.
        A WAIT prediction can be FAIL while its completion flag remains False.
        Completed predictions retain their evaluated values as histories refresh.
        Empty queries yield one successful terminal snapshot without polling.

    Notes
    -----
    This function returns an iterator, not a final-result dictionary. Validation
    and default start-time capture occur on first iteration. Exceptions propagate
    during iteration. Polls after the first are spaced by the module constant
    TELEMETRY_POLL_INTERVAL (adjust it before iterating to change cadence), and
    no updates are emitted while the synchronous provider is blocked. Closing
    the iterator stops polling.
    On normal completion, the last yielded snapshot is final; exhaustion returns
    no additional result. Exceptions or early closure may leave only partial results.

    Examples
    --------
    for result in verify_wait_telemetry(query, telemetry_query_func):
        process_update(result)
    """

    # Validate the query (will raise exception)
    check_telemetry_query(query)

    results = {'query_matches_predict': True,
               'predict_results': [None] * len(query),
               'telemetry': {},
               'query_complete': not query,
               'query_timeout': False,
               'predict_complete': [False] * len(query)}

    if not query:
        yield deepcopy(results)
        return

    predict_complete = results['predict_complete']

    # Set the boundaries of the query
    if start_time is None:
        start_time = datetime.now(timezone.utc)

    query_end_time = start_time + timedelta(seconds=timeout)

    channels_to_query = []

    # Check the query structure for errors and collect the channels to query
    for predicts in query:
        # Add the channel to a list
        if predicts.get('telem_uuid') not in channels_to_query:
            channels_to_query.append(predicts.get('telem_uuid'))
            results['telemetry'][predicts.get('telem_uuid')] = []

    # Query until the channel query is complete
    query_complete = False
    query_timeout = False

    time_out_time = query_end_time + timedelta(seconds=_TELEMETRY_QUERY_MARGIN)

    first_poll = True
    while not query_timeout and not query_complete:

        # Space out repeated polls so tight iteration cannot hammer the provider
        if first_poll:
            first_poll = False
        else:
            time.sleep(TELEMETRY_POLL_INTERVAL)

        # Query all the channels returning on collection of any data
        telem_results = telemetry_query_func(channels_to_query, timeout, lookback, start_time, ReturnOn.ANY)

        # If the timeout is in the past - set query_timeout to True
        # This feeds into the evaluation of WAIT and NOT_PRESENT conditions
        # It will also abort the loop in cases of timeouts
        query_timeout = datetime.now(timezone.utc) >= time_out_time

        # Evaluate the results
        for index, predict in enumerate(query):
            # Include the full query history within the time frame
            telemetry = telem_results.get(predict.get('telem_uuid'), [])
            results['telemetry'][predict.get('telem_uuid')] = telemetry

            if predict_complete[index]:
                continue

            # Evaluate each channel per the predicts
            evaluated_telem = evaluate_verify_condition(telemetry, predict, query_timeout)
            # Add the evaluted results 
            results['predict_results'][index] = evaluated_telem

        # As we only want to exit when all channel queries / predicts have been satisfied set query_complete to True
        query_complete = True
        results['query_matches_predict'] = True

        # Check if the query has completed
        for index, predict_result in enumerate(results['predict_results']):
            status = predict_result['verification_status']
            # If the verification_condition = NOT_PRESENT only exit on FAIL
            # Note that this also means that query_timeout = True
            if predict_result['predict']['verification_condition'] in ['NOT_PRESENT']:
                predict_complete[index] = status in ['PASS', 'FAIL', 'ERROR']
            else:
                # If Waiting - mark the query complete if the status equals PASS or ERROR
                if predict_result['predict']['verify_wait'] == 'WAIT':
                    predict_complete[index] = status in ['PASS', 'ERROR'] or (query_timeout and status == 'FAIL')
                elif predict_result['predict']['verify_wait'] == 'VERIFY':
                    predict_complete[index] = status in ['PASS', 'FAIL', 'ERROR']

            if not predict_complete[index]:
                query_complete = False
            if status != 'PASS':
                results['query_matches_predict'] = False

        results['query_complete'] = query_complete
        results['query_timeout'] = query_timeout
        results['predict_complete'] = predict_complete
        yield deepcopy(results)


def evaluate_verify_condition(telemetry, predict, query_timeout):
    """
    This function will apply the bit mask (if appropriate) and evaluate the results based on the predicts
    Parameters
    ----------
    telemetry: list
        List of channel objects. The last element is the latest.
    predict: dict
        A dictionary containing the telemetry uuid and bit-masking information and predicts to evaluate against
    query_timeout: bool
        Whether the query has timed out (for Not Present evaluation)
    Returns
    -------
    result: dict
        Dictionary containing the results
    """

    telem_uuid = predict.get('telem_uuid')

    # Create a dictionary to captures the results (starting with the predicts)
    result = {'telem_uuid': telem_uuid,
              'predict': predict,
              'actual_value': None,
              'verification_status': None,
              'data_present': False,
              'telem_details': None}

    verification_condition = predict['verification_condition']
    verification_values = predict.get('verification_values')
    prior_value = predict.get('prior_value')

    # Check if no telemetry values have been returned
    if not telemetry:
        # Check if the query is complete (timed out) and the verification type is NOT_PRESENT
        if query_timeout and verification_condition == 'NOT_PRESENT':
            # If so - verification_status = 'PASS'
            result['verification_status'] = 'PASS'
            msg = f'Telemetry:{telem_uuid} not located within time range. Verification Type: {predict["verification_condition"]} Result: {result["verification_status"]}'
            logger.info(msg)
            return result

        # If the verification type is not NOT_PRESENT the verification is FAIL
        elif query_timeout and verification_condition != 'NOT_PRESENT':
            result['verification_status'] = 'FAIL'
            msg = f'Telemetry:{telem_uuid} not located within time range. Verification Type: {predict["verification_condition"]} Result: {result["verification_status"]}'
            logger.info(msg)
            return result
        # If no timeout yet, return PENDING status
        else:
            result['verification_status'] = 'PENDING'
            return result

    # If we get here, telemetry was found
    telem = telemetry[-1]
    result['telem_details'] = telem
    result['data_present'] = True

    # Debug: Log that we found telemetry
    logger.debug(f"Found telemetry for {telem_uuid}: {telem}")

    # If the predict is targeting DN - set the evaluation value to that
    if predict['dn_eu'] == 'DN':
        result['actual_value'] = telem.get('raw_value')

    # If the predict is targeting EU
    elif predict['dn_eu'] == 'EU':
        result['actual_value'] = telem.get('eng_value')

    # Handle NOT_PRESENT case when telemetry is found
    if verification_condition == 'NOT_PRESENT':
        result['verification_status'] = 'FAIL'
        msg = (f'Telemetry:{telem_uuid} was found with value {result["actual_value"]} when NOT_PRESENT was expected. '
               f'Verification Status: FAIL')
        logger.info(msg)
        return result

    # If there is a bit mask present apply it
    if predict.get('bit_mask') is not None and predict.get('bit_op'):
        msg = f'Applying bit_mask: {predict.get("bit_mask")} bit_op: {predict.get("bit_op")} to channel_id: {telem_uuid} (DN: {telem.get("raw_value")})'
        logger.debug(msg)

        # Try applying the bit mask
        try:
            masked_value = apply_bit_mask(telem.get('raw_value'), predict['bit_mask'], predict['bit_op'])
        except BitMaskError:
            msg = f'Error applying specified bit-mask: {predict.get("bit_mask")}, bit-op: {predict.get("bit_op")}, to channel: {telem_uuid}, value: {telem.get("eng_value")}'
            logger.error(msg)
            raise InputError(msg)

        result['actual_value'] = masked_value

    # Check if a prior value was provided
    # If so compute revised actual_value based on actual_value - prior_value
    if prior_value is not None:
        old_actual_value = float(result['actual_value'])
        result['actual_value'] = old_actual_value - float(prior_value)
        msg = f'Will evaluate based on the difference between measured value and prior value ({old_actual_value} - {prior_value} = {result["actual_value"]})'
        logger.debug(msg)

     # Otherwise is follows a standard pattern
    if verification_condition == 'RECORD':
        operator = 'Record'
        if result['data_present']:
            result['verification_status'] = 'PASS'
        else:
            result['verification_status'] = 'FAIL'

    elif verification_condition == 'GREATER_THAN':
        operator = '>'
        if float(result['actual_value']) > float(verification_values[0]):
            result['verification_status'] = 'PASS'
        else:
            result['verification_status'] = 'FAIL'

    elif verification_condition == 'LESS_THAN':
        operator = '<'
        if float(result['actual_value']) < float(verification_values[0]):
            result['verification_status'] = 'PASS'
        else:
            result['verification_status'] = 'FAIL'

    elif verification_condition == 'GREATER_THAN_OR_EQUAL':
        operator = '>='
        if float(result['actual_value']) >= float(verification_values[0]):
            result['verification_status'] = 'PASS'
        else:
            result['verification_status'] = 'FAIL'

    elif verification_condition == 'LESS_THAN_OR_EQUAL':
        operator = '<='
        if float(result['actual_value']) <= float(verification_values[0]):
            result['verification_status'] = 'PASS'
        else:
            result['verification_status'] = 'FAIL'

    elif verification_condition == 'EQUAL':
        operator = '=='
        # The telemetry or predict could be a string for equal - so we will need to check
        if confirm_numeric(verification_values[0]):
            # If numeric convert both to floats when evaluating
            if float(result['actual_value']) == float(verification_values[0]):
                result['verification_status'] = 'PASS'
            else:
                result['verification_status'] = 'FAIL'
        else:
            # If not numeric, compare as strings
            if result['actual_value'] == verification_values[0]:
                result['verification_status'] = 'PASS'
            else:
                result['verification_status'] = 'FAIL'

    elif verification_condition == 'NOT_EQUAL':
        operator = '!='
        # The telemetry or predict could be a string for not equal - so we will need to check
        if confirm_numeric(verification_values[0]):
            # If numeric convert both to floats when evaluating
            if float(result['actual_value']) != float(verification_values[0]):
                result['verification_status'] = 'PASS'
            else:
                result['verification_status'] = 'FAIL'
        else:
            # If not numeric, compare as strings
            if result['actual_value'] != verification_values[0]:
                result['verification_status'] = 'PASS'
            else:
                result['verification_status'] = 'FAIL'

    elif verification_condition == 'CONTAINS':
        operator = 'contains'
        if isinstance(result['actual_value'], str) and str(verification_values[0]) in result['actual_value']:
            result['verification_status'] = 'PASS'
        else:
            result['verification_status'] = 'FAIL'

    elif verification_condition == 'INCLUSIVE_RANGE':
        operator = 'Inclusive Range'
        if float(result['actual_value']) >= float(verification_values[0]) and float(result['actual_value']) <= float(verification_values[1]):
            result['verification_status'] = 'PASS'
        else:
            result['verification_status'] = 'FAIL'

    elif verification_condition == 'EXCLUSIVE_RANGE':
        operator = 'Exclusive Range'
        if float(result['actual_value']) > float(verification_values[0]) and float(result['actual_value']) < float(verification_values[1]):
            result['verification_status'] = 'PASS'
        else:
            result['verification_status'] = 'FAIL'

    msg = f'Evaluated predict for {telem_uuid} {result["actual_value"]} {operator} {verification_values} - setting verification status to {result["verification_status"]}'
    logger.info(msg)
    return result


def check_evr_predict(predict: dict) -> None:
    """
    This function checks the provided EVR predict to ensure it is well formed

    Parameters
    ----------
    predict: dict
        An EVR predict dictionary. Only 'verification_condition' is
        required - every other field (e.g. data_path, names, levels,
        event_id, message_contains) is a provider-specific filter criterion
        consumed by the caller's evr_query_func and is not validated here.

        Example:
                        {'verification_condition': 'EXISTS',
                        'data_path': 'ops/flight/datapath1',
                        'names': 'ELEC_001_INIT',
                        'levels': 'ACTIVITY_LO',
                        'event_id': '42',
                        'message_contains': 'init complete'}
    Returns
    -------

    Raises
    ------
    InputError
        If the predict carries an unknown 'verification_condition'
    """

    # Check the Verification Condition
    if predict.get('verification_condition') not in ['EXISTS', 'DOES_NOT_EXIST']:
        msg = f'Unknown EVR Verification Condition: {predict.get("verification_condition")}. Allowable values: EXISTS or DOES_NOT_EXIST.'
        logger.error(msg)
        raise InputError(msg)


def evaluate_evr_condition(evrs, predict, query_timeout):
    """
    This function evaluates a list of EVR records matching a predict's filter
    against the predict's existence condition.

    Parameters
    ----------
    evrs: list
        List of EVR record objects matching the predict's filter, earliest
        first. The last element is the most recent.
    predict: dict
        A dictionary containing the verification condition (EXISTS or
        DOES_NOT_EXIST) and provider-specific filter fields
    query_timeout: bool
        Whether the query has timed out (existence evaluation is only
        conclusive at the deadline for both conditions)
    Returns
    -------
    result: dict
        Dictionary containing the results
    """

    # Create a dictionary to captures the results (starting with the predicts)
    result = {'predict': predict,
              'verification_status': None,
              'data_present': False,
              'match_count': 0,
              'evr_details': None}

    verification_condition = predict['verification_condition']

    # Matching EVRs were found within the query window
    if evrs:
        result['data_present'] = True
        result['match_count'] = len(evrs)
        result['evr_details'] = evrs[0]

        if verification_condition == 'EXISTS':
            result['verification_status'] = 'PASS'
        else:
            # DOES_NOT_EXIST - a matching EVR was found when none was expected
            result['verification_status'] = 'FAIL'

        msg = (f'Found {result["match_count"]} EVR(s) matching predict. '
               f'Verification Type: {verification_condition} '
               f'Result: {result["verification_status"]}')
        logger.info(msg)
        return result

    # No matching EVRs - the outcome depends on whether the window has closed
    if query_timeout:
        result['verification_status'] = ('FAIL' if verification_condition == 'EXISTS'
                                         else 'PASS')
        msg = (f'No EVRs matching predict located within time range. '
               f'Verification Type: {verification_condition} '
               f'Result: {result["verification_status"]}')
        logger.info(msg)
        return result

    result['verification_status'] = 'PENDING'
    return result


def verify_wait_evr(predict: dict, evr_query_func: callable, start_time: datetime = None, timeout: int = 60, lookback: int = 0) -> Iterator[dict]:
    """
    This function will query for EVRs matching a single predict's filter and
    evaluate them against the predict's existence condition
    Parameters
    ----------
    predict: dict
        An EVR predict dictionary. Only 'verification_condition' is
        required; every other field is a provider-specific filter criterion
        passed through to evr_query_func.
        Example:
                        {'verification_condition': 'EXISTS',
                        'data_path': 'ops/flight/datapath1',
                        'names': 'ELEC_001_INIT',
                        'levels': 'ACTIVITY_LO',
                        'event_id': '42',
                        'message_contains': 'init complete'}
    evr_query_func: callable
        A function that queries for EVR records matching the predict's
        filter. It is called once per poll with the predict dict and must
        return the matching EVR records as a list, earliest first.
        Use functools.partial to pass any other required arguments to your
        query function (e.g. session_id).
    start_time: datetime object
        The start time of the query (use now if not provided)
    timeout: int
        How much time to look for the EVRs, from the start_time, before giving up (default 60)
    lookback: int
        How much time to "look back" from the start_time for the EVRs (default 0)
    Yields
    ------
    results: dict
        Independent deep-copied snapshots after each evaluated poll, including
        unchanged polls and the terminal poll. Each snapshot contains:
        predict_result: The evaluated predict result (see
            evaluate_evr_condition).
        evrs: The latest matching EVR records, earliest first.
        complete: True when the prediction is terminal, not necessarily PASS.
        query_timeout: Whether the post-poll timeout check reached the deadline.

    Notes
    -----
    This function returns an iterator, not a final-result dictionary. Validation
    and default start-time capture occur on first iteration. Exceptions propagate
    during iteration. Polls after the first are spaced by the module constant
    TELEMETRY_POLL_INTERVAL (adjust it before iterating to change cadence), and
    no updates are emitted while the synchronous provider is blocked. Closing
    the iterator stops polling.
    On normal completion, the last yielded snapshot is final; exhaustion returns
    no additional result. Exceptions or early closure may leave only partial results.

    Examples
    --------
    for result in verify_wait_evr(predict, evr_query_func):
        process_update(result)
    """

    # Validate the predict (will raise exception)
    check_evr_predict(predict)

    # Set the boundaries of the query
    if start_time is None:
        start_time = datetime.now(timezone.utc)

    time_out_time = start_time + timedelta(seconds=timeout + _TELEMETRY_QUERY_MARGIN)

    # Query until the EVR predict resolves or the deadline passes
    complete = False
    query_timeout = False

    first_poll = True
    while not query_timeout and not complete:

        # Space out repeated polls so tight iteration cannot hammer the provider
        if first_poll:
            first_poll = False
        else:
            time.sleep(TELEMETRY_POLL_INTERVAL)

        # Query the EVR records matching this predict's filter
        evrs = evr_query_func(predict, timeout, lookback, start_time, ReturnOn.ANY)

        # If the timeout is in the past - set query_timeout to True
        # This feeds into the evaluation of EXISTS and DOES_NOT_EXIST conditions
        # It will also abort the loop in cases of timeouts
        query_timeout = datetime.now(timezone.utc) >= time_out_time

        # Evaluate the records against the predict
        predict_result = evaluate_evr_condition(evrs, predict, query_timeout)
        status = predict_result['verification_status']

        # Check if the predict has resolved:
        # - DOES_NOT_EXIST: terminal on FAIL (a match was found) or PASS
        #   (no match by the deadline)
        # - EXISTS: terminal on PASS or ERROR, or on FAIL at the deadline
        if predict['verification_condition'] == 'DOES_NOT_EXIST':
            complete = status in ['PASS', 'FAIL', 'ERROR']
        else:
            complete = status in ['PASS', 'ERROR'] or (query_timeout and status == 'FAIL')

        yield {'predict_result': deepcopy(predict_result),
               'evrs': deepcopy(evrs),
               'complete': complete,
               'query_timeout': query_timeout}


def get_telem_prior_value(input_dict, telem_name):
    """
    Look up a telemetry point's prior value from the pre-populated input state, used
    when an entry's verify_on == 'CHANGE'.

    Parameters
    ----------
    input_dict: dict
        The full custom script input dictionary. Prior values live in
        ``input_dict['states']['channel_variables']``, keyed by telem_uuid.
    telem_name: str
        The telem name to look up

    Returns
    -------
    The prior value if present, otherwise None
    """
    channel_variables = (input_dict or {}).get('states', {}).get('channel_variables') or {}

    if telem_name in channel_variables:
        return channel_variables[telem_name]

    logger.info(f'No prior value found for telemetry: {telem_name}')
    return None


def parse_telem_input(input_value, field):
    """
    Parse an Ingenium telemetry special input and return the requested component.

    Ingenium supplies flight and sim telemetry special inputs to custom
    scripts as a comma-delimited string in the form ``'uuid,name'``.

    Parameters
    ----------
    input_value: str
        The raw special input value in the form ``'uuid,name'``
    field: str
        Which component to return: 'id' (the telemetry uuid) or
        'name' (the channel name)

    Returns
    -------
    str
        The requested component

    Raises
    ------
    InputError
        If input_value is not a two-field comma-delimited string, if the
        requested field is not present, or if field is not 'id' or 'name'
    """
    if field not in ('id', 'name'):
        msg = f'Invalid field requested: {field}. Allowable values: id, name.'
        logger.error(msg)
        raise InputError(msg)

    if not isinstance(input_value, str):
        msg = f'Telemetry input must be a comma-delimited string: {input_value}'
        logger.error(msg)
        raise InputError(msg)

    components = [value.strip() for value in input_value.split(',')]
    if len(components) != 2:
        msg = f'Telemetry input must contain two comma-delimited fields (uuid,name): {input_value}'
        logger.error(msg)
        raise InputError(msg)

    requested = components[0] if field == 'id' else components[1]
    if not requested:
        msg = f'Telemetry input does not contain a {field}: {input_value}'
        logger.error(msg)
        raise InputError(msg)

    return requested


def get_input_output_paths(error_msg):
    '''
    Get absolute paths of input and output files from command line arguments.

    Command line argument can be a relative path with respect to the current working directory.
    Relative paths will be translated to absolute paths.

    WARNING: If at least two input arguments are not provided, this function will exit the python process.

    Parameters
    --------
    error_msg: str
        error_msg Message will be printed before exit if not sufficient input arguments were provided.

    Returns
    --------
    input_file_abs_path: str
        Absoluate path of input json file
    output_file_abs_path: str
        Absoluate path of output json file        
    '''    
    if len(sys.argv) < 3:
        logger.error(error_msg)
        raise InputError(error_msg)

    input_file_abs_path = os.path.abspath(sys.argv[1])
    output_file_abs_path = os.path.abspath(sys.argv[2])

    return (input_file_abs_path, output_file_abs_path)   


def read_input_file(input_file_abs_path):
    '''
    Read input JSON file

    Parameters
    --------
    input_file_abs_path: str
        Absolute path of the input JSON file    

    Returns
    --------
    dict
        Content of the input json file
    '''

    try:
        with open(input_file_abs_path) as json_file:
            return json.load(json_file, object_pairs_hook=OrderedDict)
    except (FileNotFoundError, IOError, OSError) as e:
        msg = f"Unable to read input file: {input_file_abs_path}"
        logger.error(msg)
        logger.error(traceback.format_exc())
        raise InputError(msg) from e
    except json.JSONDecodeError as e:
        msg = f"Unable to parse JSON from file {input_file_abs_path}"
        logger.error(msg)
        logger.error(traceback.format_exc())
        raise InputError(msg) from e


def write_output_file(output_dict, output_file_abs_path):
    '''
    Write the output file

    If the output file exists, it will be overwritten.

    Parameters
    --------
    output_dict: dict
        Partial or full content of outputs
    output_file_abs_path: str
        Absolute path of the output JSON file    

    Returns
    --------
    None
    '''

    try:
        with open(output_file_abs_path, "w") as outfile:
            json.dump(output_dict, outfile, indent=4)
    except (IOError, OSError) as e:
        msg = f"Unable to write to output file: {output_file_abs_path}"
        logger.error(msg)
        logger.error(traceback.format_exc())
        raise InputError(msg) from e
    except TypeError as e:
        msg = f'Unable to serialize output to JSON for file {output_file_abs_path}'
        logger.error(msg)
        logger.error(traceback.format_exc())
        raise InputError(msg) from e


def write_series_file(series_data, output_dir):
    '''
    Write the series data to a file

    Parameters
    --------
    series_data: dict
        Partial or full content of outputs
    output_file_abs_path: str
        Absolute path of the output JSON file

    Returns
    --------
    None
    '''

    output_file_loc = os.path.join(output_dir, 'series.json')

    try:
        with open(output_file_loc, "w") as outfile:
            json.dump(series_data, outfile, indent=4)
    except (IOError, OSError) as e:
        msg = f"Unable to write to output file: {output_file_loc}"
        logger.error(msg)
        logger.error(traceback.format_exc())
        raise InputError(msg) from e
    except TypeError as e:
        msg = f'Unable to serialize output to JSON for file {output_file_loc}'
        logger.error(msg)
        logger.error(traceback.format_exc())
        raise InputError(msg) from e


def init_output_dict(input_dict, outputs=None, entry_outputs=None):
    """
    Initialize the custom script output dictionary and entries.

    Deep-copies ``input_dict['entries']``, marks each entry PENDING with
    ``entry_outputs`` defaults, and builds the output dictionary with the
    fixed Ingenium ``states`` base structure (``variables``,
    ``channel_variables``, ``manual_input_variables``,
    ``mil_1553_variables``) as fresh empty dicts.

    The ``states`` content is not populated from the input - what a step
    publishes as state is step-specific and should be filled in by the
    caller (e.g. latest telemetry values under ``channel_variables``).

    Parameters
    ----------
    input_dict: dict
        The full custom script input dictionary
    outputs: dict
        Optional top-level 'outputs' defaults to include in the output dict
    entry_outputs: dict
        Optional default ``entry_outputs`` applied to each entry (copied
        per entry so entries do not share a mutable dict)

    Returns
    -------
    dict
        The initialized output dictionary. Entries are accessible via
        ``output_dict['entries']``; mutating them updates the output.
    """
    entries = deepcopy(input_dict.get('entries', []))
    for entry in entries:
        entry['verification_status'] = 'PENDING'
        entry['entry_outputs'] = dict(entry_outputs) if entry_outputs else {}

    output_dict = {
        'states': {key: {} for key in _STATES_BASE_KEYS},
        'custom_script_status': 'PENDING',
        'entries': entries,
    }
    if outputs is not None:
        output_dict['outputs'] = outputs

    return output_dict


def aggregate_verification_status(entries):
    """
    Aggregate entry verification_status values into a custom_script_status.

    Precedence is ERROR > FAIL > PASS: any ERROR yields 'ERROR', otherwise
    any FAIL yields 'FAIL', otherwise 'PASS' (including entries still
    PENDING and an empty entries list).

    Parameters
    ----------
    entries: list
        The list of entries (each with 'verification_status')

    Returns
    -------
    str
        'ERROR', 'FAIL', or 'PASS'
    """
    statuses = [entry.get('verification_status') for entry in entries]
    if 'ERROR' in statuses:
        return 'ERROR'
    if 'FAIL' in statuses:
        return 'FAIL'
    return 'PASS'


def abort_script(output_dict, output_file_abs_path, msg):
    """
    Abort a custom script with an ERROR status.

    Logs ``msg`` at error level, records it in ``output_summary``, sets
    ``custom_script_status`` to 'ERROR', persists the output file, and
    exits the process. Ingenium treats the script as done once
    ``custom_script_status`` is no longer 'PENDING'; failing entries are
    identified in the summary text rather than flagged individually.

    WARNING: This function exits the python process (sys.exit(-1)).

    Parameters
    ----------
    output_dict: dict
        The output dictionary to persist before exiting
    output_file_abs_path: str
        Absolute path of the output JSON file
    msg: str
        Error message recorded in 'output_summary' and logged

    Returns
    -------
    None (does not return)
    """
    logger.error(msg)
    output_dict['output_summary'] = msg
    output_dict['custom_script_status'] = 'ERROR'
    write_output_file(output_dict, output_file_abs_path)
    sys.exit(-1)


def build_telem_series(telem_requests, telem_rows_by_datapath,
                       event_requests, event_results, time_domain):
    """
    Build a series.json structure for telemetry and event data:

        {'telem_series': {'timetype': <time_domain>, 'series': [...]}}

    One HORIZONTAL series per requested (telem_id, dn_eu), named by
    telem_id ('<id> (DN)'/'<id> (EU)' only when the same id is graphed both
    ways). One VERTICAL series per unique event name, labelled by each
    record's message.

    Parameters
    ----------
    telem_requests: list
        List of telemetry request dicts: {'datapath', 'telem_id', 'dn_eu'}
        where dn_eu is 'DN' or 'EU'
    telem_rows_by_datapath: dict
        {datapath: [row]} of telemetry query rows. Rows carry 'channel_id',
        'dn', 'eu', and the time column named by ``time_domain.lower()``
    event_requests: list
        List of event request dicts. Each needs 'key' (lookup into
        ``event_results``) and 'event_name' (fallback series label)
    event_results: dict
        {event_request['key']: [row]} of event query rows. Rows carry
        'name', 'message', and the time column named by
        ``time_domain.lower()``
    time_domain: str
        Time domain graphed on the x axis (e.g. 'ERT', 'SCET', 'SCLK');
        the matching lowercase row column supplies each point's x value

    Returns
    -------
    dict
        The series structure ready for write_series_file

    Notes
    -----
    Point x values are the raw row time values passed through
    coerce_numeric (numeric strings like SCLK become floats; time strings
    pass through unchanged) - no time format conversion is applied.
    """
    time_col = time_domain.lower()
    series_list = []

    dn_eus_by_telem = {}
    for req in telem_requests:
        dn_eus_by_telem.setdefault(req['telem_id'], set()).add(req['dn_eu'])

    seen_telem_series = set()
    for req in telem_requests:
        key = (req['telem_id'], req['dn_eu'])
        if key in seen_telem_series:
            continue
        seen_telem_series.add(key)
        name = req['telem_id']
        if len(dn_eus_by_telem[name]) > 1:
            name = f"{name} ({req['dn_eu']})"
        value_col = 'dn' if req['dn_eu'] == 'DN' else 'eu'
        data = []
        for row in telem_rows_by_datapath.get(req['datapath'], []):
            if row.get('channel_id') != req['telem_id']:
                continue
            raw = row.get(time_col)
            if raw in (None, ''):
                continue
            data.append((coerce_numeric(raw), coerce_numeric(row.get(value_col))))
        data.sort(key=lambda point: point[0])
        series_list.append({'name': name, 'series_type': 'HORIZONTAL', 'data': data})

    event_points_by_name = {}
    for req in event_requests:
        for row in event_results.get(req['key'], []):
            name = req['event_name'] or row.get('name') or 'UNKNOWN'
            raw = row.get(time_col)
            if raw in (None, ''):
                continue
            event_points_by_name.setdefault(name, set()).add(
                (coerce_numeric(raw), row.get('message') or name))

    for name, points in event_points_by_name.items():
        series_list.append({
            'name': name,
            'series_type': 'VERTICAL',
            'data': sorted(points, key=lambda point: point[0]),
        })

    for i, series in enumerate(series_list):
        series['color'] = SERIES_COLOR_PALETTE[i % len(SERIES_COLOR_PALETTE)]

    return {'telem_series': {'timetype': time_domain, 'series': series_list}}