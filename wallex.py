# -*- coding: utf-8 -*-
"""
wallex.py

A lightweight Python SDK for the Wallex exchange (https://wallex.ir) REST API.

It wraps the most common public (market data) and private (account/trading)
endpoints with small, dependency-light helper functions and built-in retry
logic for transient network errors.

Authentication
--------------
Private endpoints require an API key. Set it once after importing the module:

    import wallex as wlx
    wlx.wallex_api_key = "YOUR_API_KEY"

Notes
-----
* Throughout the SDK, "TMN" refers to Toman (displayed as IRT on some
  endpoints), e.g. the market symbol "BTCTMN".
* All prices/quantities returned by the API are strings; helpers cast the
  fields they need to float where appropriate.
"""

import time

import requests
import pyotp


# The API key used for all authenticated (private) requests.
# Set this from your application before calling any private endpoint:
#   wallex.wallex_api_key = "YOUR_API_KEY"
wallex_api_key = None

# Base URL for the Wallex REST API.
BASE_URL = "https://api.wallex.ir"


# =====================================================================
# Public market-data endpoints
# =====================================================================

def get_quantity_precision(market):
    """Return the quantity/price precision (decimals) for a market.

    Note: TMN is used as IRT on this endpoint, e.g. market="BTCTMN".

    Returns:
        dict: {'q': <quantity precision>, 'p': <price precision>}
    """
    url = f'{BASE_URL}/v1/markets'
    res = requests.get(url).json()['result']['symbols'][market]
    quantity_precision = res['stepSize']
    price_precision = res['tickSize']
    return {'q': quantity_precision, 'p': price_precision}


def get_best_bid_ask(market, count=2):
    """Fetch the top `count` levels of the order book for a market.

    Args:
        market (str): Market symbol, e.g. "BTCTMN" or "USDTTMN".
        count (int): Number of price levels to return per side.

    Returns:
        dict: {'bid': [{'price': float, 'vol': float}, ...],
               'ask': [{'price': float, 'vol': float}, ...]}
        On repeated failure returns the tuple ('server_error', 'server_error').
    """
    url = f'{BASE_URL}/v1/depth?symbol={market}'
    attempt = 0
    while attempt < 10:
        try:
            res = requests.get(url).json()
            break
        except Exception:
            attempt += 1
            time.sleep(1.5)
    if attempt == 10:
        return 'server_error', 'server_error'
    asks_list = []
    bids_list = []
    res = res['result']
    for i in range(count):
        bids_list.append({"price": float(res['bid'][i]['price']), "vol": float(res["bid"][i]['quantity'])})
        asks_list.append({"price": float(res['ask'][i]['price']), "vol": float(res["ask"][i]['quantity'])})
    return {'bid': bids_list, 'ask': asks_list}


def get_trades_list(symbol):
    """Return the list of recent public trades for a market symbol.

    Retries up to 20 times on network errors.
    """
    url = f'{BASE_URL}/v1/trades?symbol={symbol}'
    for i in range(20):
        try:
            response = requests.get(url, timeout=30)
            return response.json()
        except Exception as e:
            print(e)


# =====================================================================
# Private trading endpoints (require wallex_api_key)
# =====================================================================

def new_order(side,
              quantity,
              market,
              price=None,
              order_type='LIMIT',
              clientOrderId=None):
    """Place a new order (LIMIT by default).

    Quantity and price are rounded to the market's precision before sending.

    Args:
        side (str): "buy" or "sell".
        quantity (float): Order quantity in base asset.
        market (str): Market symbol, e.g. "BTCTMN".
        price (float): Limit price (required for LIMIT orders).
        order_type (str): "LIMIT" or "MARKET".
        clientOrderId (str): Optional client-side order id.

    Returns:
        dict: The API response. On repeated failure returns
              ('server_error', 'server_error').
    """
    quantity_precision, price_precision = get_quantity_precision(market).values()
    if quantity_precision != 0:
        quantity = round(int(quantity * (10 ** quantity_precision)) / (10 ** quantity_precision), quantity_precision)
    else:
        quantity = int(quantity)
    if price_precision != 0 and order_type == 'LIMIT':
        price = round(price, price_precision)
        print("price:", price)
    elif order_type == 'LIMIT':
        price = int(price)
        print('price:', price)

    if clientOrderId is not None:
        data = {
            "symbol": market,
            "side": side,
            "type": order_type,
            "quantity": quantity,
            "price": 1 if not price else price,
            "client_id": None if not clientOrderId else clientOrderId,
        }
    else:
        data = {
            "symbol": market,
            "side": side,
            "type": order_type,
            "quantity": quantity,
            "price": 1 if not price else price
        }

    head = {'X-API-Key': wallex_api_key}
    url = f'{BASE_URL}/v1/account/orders'
    attempt = 0
    while attempt < 10:
        try:
            result = requests.post(url, headers=head, json=data)
            break
        except Exception:
            attempt += 1
            print("ERROR while placing order on Wallex! attempt count:", attempt)
            time.sleep(1.5)
    if attempt == 10:
        return 'server_error', 'server_error'

    result = result.json()
    return result
# Example return:
# {'result': {'symbol': 'TONUSDT',
#   'type': 'LIMIT',
#   'side': 'BUY',
#   'clientOrderId': 'LIMIT-9cb33fb3-b052-4f9d-a152-f92d5168567a',
#   'transactTime': 1722936818,
#   'price': '5.0000000000000000',
#   'origQty': '4.0000000000000000',
#   'executedSum': '0.0000000000000000',
#   'executedQty': '0.0000000000000000',
#   'executedPrice': '5.0000000000000000',
#   'sum': '20.0000000000000000',
#   'executedPercent': 0,
#   'status': 'NEW',
#   'active': True,
#   'fills': []},
#  'message': 'Order placed',
#  'success': True}


def new_order_market(side,
                     quantity,
                     market,
                     order_type='MARKET'):
    """Place a MARKET order.

    Args:
        side (str): "buy" or "sell".
        quantity (float): Order quantity in base asset.
        market (str): Market symbol, e.g. "BTCTMN".
        order_type (str): Order type, defaults to "MARKET".

    Returns:
        dict: The API response.
    """
    data = {
        "symbol": market,
        "side": side,
        "type": order_type,
        "quantity": quantity
    }
    head = {'X-API-Key': wallex_api_key}
    url = f'{BASE_URL}/v1/account/orders'
    result = requests.post(url, json=data, headers=head)
    result = result.json()
    return result


def get_wallex_open_orders(market=None):
    """Return the account's open orders, optionally filtered by market.

    Args:
        market (str): Optional market symbol to filter by, e.g. "DOGEUSDT".

    Returns:
        list: A list of open-order dicts.
    """
    head = {'X-API-Key': wallex_api_key}
    url = f'{BASE_URL}/v1/account/openOrders'
    a = requests.get(url, headers=head).json()['result']['orders']
    if market:
        a = list(filter(lambda x: x['symbol'] == market, a))
    return a
# Example return:
# [{'symbol': 'DOGEUSDT',
#   'type': 'LIMIT',
#   'side': 'SELL',
#   'clientOrderId': 'LIMIT-9cb33748-8f56-461f-bfa7-8b8b06ffa35c',
#   'price': '0.0967000000000000',
#   'origQty': '140.0000000000000000',
#   'origSum': '13.5380000000000000',
#   'executedSum': '0.0000000000000000',
#   'executedQty': '0.0000000000000000',
#   'executedPrice': '0.0967000000000000',
#   'sum': '13.5380000000000000',
#   'executedPercent': 0,
#   'status': 'NEW',
#   'active': True,
#   'created_at': '2024-08-06T09:10:05.000000Z'}]


def check_order(orderId):
    """Fetch the current status of an order by its client order id.

    Retries up to 10 times on network errors.

    Returns:
        dict: The API response, or the string 'server error!' on failure.
    """
    head = {'X-API-Key': wallex_api_key}
    url = f'{BASE_URL}/v1/account/orders/{orderId}'
    try_count = 0
    while try_count < 10:
        try:
            result = requests.get(url, headers=head).json()
            return result
        except Exception:
            try_count += 1
            time.sleep(.2)

    print('server error')
    return 'server error!'
# Example return:
# {'result': {'symbol': 'DOGEUSDT',
#   'type': 'LIMIT',
#   'side': 'SELL',
#   'clientOrderId': 'LIMIT-9cb33748-8f56-461f-bfa7-8b8b06ffa35c',
#   'transactTime': 1722935405,
#   'price': '0.0967000000000000',
#   'origQty': '140.0000000000000000',
#   'executedSum': '0.0000000000000000',
#   'executedQty': '0.0000000000000000',
#   'executedPrice': '0.0967000000000000',
#   'sum': '13.5380000000000000',
#   'executedPercent': 0,
#   'status': 'CANCELED',
#   'active': False,
#   'fills': []},
#  'message': 'The operation was successful',
#  'success': True}


def get_balance(symbol=None, free=True):
    """Return account balances.

    Args:
        symbol (str): Optional asset symbol, e.g. "USDT" or "TMN".
            If None, the full balances dict is returned.
        free (bool): When a symbol is given, if True return the available
            (value - locked) amount; if False return the total value.

    Returns:
        float or dict: A float amount when `symbol` is given, otherwise the
        full balances dict.
    """
    url = f'{BASE_URL}/v1/account/balances'
    head = {'X-API-Key': wallex_api_key}
    result = requests.get(url, headers=head)
    result = result.json()['result']['balances']

    if symbol is not None:
        if free:
            result = float(result[symbol]['value']) - float(result[symbol]['locked'])
            return result
        else:
            result = float(result[symbol]['value'])
            return result
    else:
        return result


def cancel_order_wallex(orderId):
    """Cancel an order by its id, retrying on transient errors.

    If the API responds with a non-final result, the call retries recursively
    after a short delay until the order is confirmed cancelled or not found.

    Returns:
        dict: The API response.
    """
    head = {'X-API-Key': wallex_api_key}
    url = f'{BASE_URL}/v1/account/orders/' + orderId
    try_count = 0
    while try_count < 15:
        try:
            result = requests.delete(url, headers=head)
            break
        except Exception:
            try_count += 1
    if try_count == 15:
        print('server error')
        return 'server error'
    result = result.json()

    # 'لغو' is the Persian word for "cancelled" that the API returns on success.
    if ('لغو' in result['message'] or result['success'] or (result['result'] and not result['result'].get('active'))):
        return result
    elif result['message'] == 'Not Found':
        print("The order id is not correct!")
        return result
    else:
        print(result)
        time.sleep(.5)
        cancel_order_wallex(orderId)
# Example return:
# {'result': {'symbol': 'TONUSDT',
#   'type': 'LIMIT',
#   'side': 'BUY',
#   'clientOrderId': 'LIMIT-9cb33fb3-b052-4f9d-a152-f92d5168567a',
#   'transactTime': 1722936818,
#   'price': '5.0000000000000000',
#   'origQty': '4.0000000000000000',
#   'executedSum': '0.0000000000000000',
#   'executedQty': '0.0000000000000000',
#   'executedPrice': '5.0000000000000000',
#   'sum': '20.0000000000000000',
#   'executedPercent': 0,
#   'status': 'CANCELED',
#   'active': False,
#   'fills': []},
#  'message': 'Order cancelled',
#  'success': True}


# =====================================================================
# Private wallet endpoints (deposits / withdrawals)
# =====================================================================

def withdraw(coin, network, value, wallet_add, memo=None):
    """Request a crypto withdrawal.

    Args:
        coin (str): Asset key, e.g. "USDT".
        network (str): Network name, e.g. "TRC20".
        value (float): Amount to withdraw.
        wallet_add (str): Destination wallet address.
        memo (str): Optional memo/tag for networks that require it.

    Returns:
        dict: The API response.
    """
    if memo is not None:
        data = {
            "coin": coin,
            "network": network,
            "value": value,
            "wallet_address": wallet_add,
            "memo": memo
        }
    else:
        data = {
            "coin": coin,
            "network": network,
            "value": value,
            "wallet_address": wallet_add
        }

    head = {'X-API-Key': wallex_api_key}
    url = f'{BASE_URL}/v1/account/crypto-withdrawal'
    result = requests.post(url, json=data, headers=head)
    return result.json()
# Example return:
# {'result': {'id': 2005448879,
#   'asset': 'FTM',
#   'amount': '5.00000000',
#   'wallet_address': '0xa79b9568355847cc07c7cdda8ec1f31e18cac154',
#   'memo': None,
#   'fee': '',
#   'txHash': None,
#   'block_explorer_link': None,
#   'status': 'InProgress',
#   ... },
#  'message': 'Withdrawal request registered',
#  'success': True}


def tmn_withdraw(value, identifier, secret_key, agent='jibit'):
    """Request a Toman (TMN) withdrawal to a bank/agent transfer target.

    This endpoint requires a TOTP two-factor code, generated from your own
    TOTP secret key. Never hardcode secrets in source control.

    Args:
        value (float): Amount to withdraw (in Toman).
        identifier (str): The destination account/card identifier.
        secret_key (str): Your TOTP secret used to generate the 2FA code.
        agent (str): The withdrawal agent, defaults to "jibit".

    Returns:
        requests.Response: The raw HTTP response.
    """
    url = f"{BASE_URL}/v1/account/money-withdrawal/agent/transfer"
    totp = pyotp.TOTP(secret_key)
    current_otp = totp.now()  # Generate the current OTP
    print("Current OTP:", current_otp)
    two_f = current_otp

    head = {"Content-Type": "application/json", 'X-API-Key': wallex_api_key}
    data = {'identifier': identifier, 'value': value, 'code': two_f, 'agent': agent}
    try_count = 0
    while try_count < 15:
        try:
            response = requests.post(url, headers=head, json=data)
            return response
        except Exception as e:
            try_count += 1
            print("Error in Wallex TMN withdrawal!")
            print(e)


def get_withdrawals():
    """Return the account's crypto withdrawal history."""
    url = f'{BASE_URL}/v1/account/crypto-withdrawal'
    head = {'X-API-Key': wallex_api_key}
    result = requests.get(url, headers=head).json()
    return result


# Backwards-compatible alias for the original (misspelled) function name.
get_withdras = get_withdrawals


def get_deposits():
    """Return the account's crypto deposit history."""
    url = f'{BASE_URL}/v1/account/crypto-deposit'
    head = {'X-API-Key': wallex_api_key}
    result = requests.get(url, headers=head).json()
    return result


def get_money_deposits(bearer_token, per_page=None, page=None):
    """Return the account's Toman (money) deposit history.

    This endpoint authenticates with a Bearer token rather than the X-API-Key
    header. Pass the token explicitly; do not hardcode it.

    Args:
        bearer_token (str): The Bearer authorization token.
        per_page (int): Optional page size.
        page (int): Optional page number.

    Returns:
        requests.Response: The raw HTTP response.
    """
    url = f'{BASE_URL}/v1/account/money-deposit'
    head = {'authorization': f'Bearer {bearer_token}'}
    body = {'per_page': per_page, 'page': page}
    result = requests.get(url, headers=head, params=body)
    return result
