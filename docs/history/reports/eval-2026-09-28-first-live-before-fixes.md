# Eval 2026-09-28 (live)

Моделей у golden set: 15; з відповіддю: 15; пар для ідентифікації: 186.
Еталон (`data/golden/*.yaml`) позначено `needs_review: true`: його ще не підтвердила людина, тому метрики попередні.

## Підсумок проти цілей

| Метрика | Значення | Ціль | Статус |
|---|---|---|---|
| Precision ідентифікації | 96.2% (TP 50, FP 2) | ≥ 99% | НЕ досягнуто |
| Recall ідентифікації | 96.2% (TP 50, FN 2) | ≥ 85% | досягнуто |
| Частка пар, що дійшли до кроку 5 (судження) | 0.5% (1/186) | якомога менше | — |
| Відповіді з даними чужої моделі | 13.3% | ≤ 1% | НЕ досягнуто |
| Точність критичних атрибутів | 68.3% (28/41) | ≥ 95% | НЕ досягнуто |
| Покриття (≥3 джерела, ≥1 виробник/топ-ритейлер) | 66.7% | 100% | НЕ досягнуто |
| Успішність фетчу топ-ритейлерів | 100.0% | ≥ 90% | досягнуто |
| Latency p50 / p95 | 6.402 s / 22.391 s | — | — |
| Середня вартість запиту | $0.000 | ≤ $0.01 | досягнуто |

Негативні пари не прийняті: 132.

## По моделях

| Модель | Specs (verified/disputed) | Offers | Reviews | Джерел | Покриття | Атрибути | Чужі URL | needs_judgment | Latency, s | Помилка |
|---|---|---|---|---|---|---|---|---|---|---|
| Electrolux EW6SN406WI | 0/45 | 0 | 0 | 0 | ні | 0/0 | 0 | 1 | 56.0 |  |
| LG F2J3WN0W | 64/4 | 2 | 30 | 3 | так | 2/5 | 0 | 0 | 3.2 |  |
| LG F2J3WS2W | 47/11 | 4 | 30 | 3 | так | 0/3 | 1 | 0 | 4.2 |  |
| Whirlpool FFB 7038 BV UA | 0/0 | 0 | 0 | 0 | ні | 0/0 | 0 | 0 | 19.4 |  |
| LG GA-B509SQKL | 0/0 | 0 | 0 | 0 | ні | 0/0 | 0 | 0 | 5.5 |  |
| LG GA-B509SQKM | 96/6 | 5 | 30 | 8 | так | 7/7 | 0 | 0 | 11.7 |  |
| Gorenje NRK6192AXL4 | 51/4 | 3 | 30 | 3 | так | 4/7 | 0 | 1 | 6.4 |  |
| Indesit OMTWSE 61051 WK UA | 50/3 | 1 | 30 | 3 | так | 6/7 | 0 | 0 | 3.1 |  |
| Samsung RB38C676ES9/UA | 60/26 | 5 | 30 | 4 | так | 4/7 | 0 | 0 | 9.6 |  |
| Samsung RB38T600FSA/UA | 67/54 | 6 | 30 | 6 | так | 0/0 | 0 | 0 | 10.0 |  |
| Bosch SMS4HVI33E | 0/0 | 0 | 0 | 0 | ні | 0/0 | 0 | 0 | 5.4 |  |
| Bosch SMS4IKC62T | 41/31 | 4 | 19 | 4 | так | 4/4 | 0 | 0 | 3.9 |  |
| Bosch WAN28263UA | 64/6 | 3 | 3 | 3 | так | 1/1 | 0 | 0 | 7.0 |  |
| Beko WUE6512XAW | 54/5 | 3 | 30 | 3 | так | 0/0 | 1 | 0 | 22.4 |  |
| Samsung WW80T4020EE/UA | 0/0 | 0 | 0 | 0 | ні | 0/0 | 0 | 0 | 5.2 |  |

## Розбіжності атрибутів з еталоном

- F2J3WN0W: width: golden 66 vs answer 60
- F2J3WN0W: height: golden 89 vs answer 85
- F2J3WN0W: depth: golden 54 vs answer 44
- F2J3WS2W: width: golden 66 vs answer 60
- F2J3WS2W: height: golden 89 vs answer 85
- F2J3WS2W: depth: golden 54 vs answer 44
- NRK6192AXL4: energy_class: golden E vs answer A++
- NRK6192AXL4: noise_level: golden C vs answer 38
- NRK6192AXL4: volume_total: golden 300 vs answer 302
- OMTWSE 61051 WK UA: max_load: golden Front loader vs answer 6
- RB38C676ES9/UA: freezer_volume: golden 114 vs answer 112
- RB38C676ES9/UA: fridge_volume: golden 276 vs answer 273
- RB38C676ES9/UA: energy_class: golden E vs answer A+

## Помилки ідентифікації

- запит FFB 7038 BV UA, сторінка моделі FFB 7038 BV UA: needs_judgment (unknown_suffix) — https://allo.ua/ua/stiralnye-mashiny/stiral-naja-mashina-whirlpool-ffb-7038-bv-270019.html
- запит RB38C676ES9/UA, сторінка моделі RB38C676EEL: same (mpn_match) — https://allo.ua/ua/holodilniki/holodil-nik-samsung-rb38c676eel-ua-m130935.html
- запит RB38T600FSA/UA, сторінка моделі RB38T600FSA/UA: different (model_not_on_page) — https://allo.ua/ua/holodilniki/holodil-nik-samsung-rb38t600fsa-ua-1.html
- запит WUE6512XAW, сторінка моделі WUE6512XWW: same (mpn_match) — https://allo.ua/ua/stiralnye-mashiny/beko-wue6512xww-1.html

## Чужі джерела у відповідях

- F2J3WS2W: https://allo.ua/ua/stiralnye-mashiny/lg-f2j3hs2w-1.html
- WUE6512XAW: https://allo.ua/ua/stiralnye-mashiny/beko-wue6512xww-1.html

## Успішність фетчу по доменах

| Домен | Успішно | Усього | Частка |
|---|---|---|---|
| 1box.com.ua | 1 | 1 | 100.0% |
| allo.ua | 58 | 58 | 100.0% |
| beko.com | 0 | 1 | 0.0% |
| bosch-home.pl | 1 | 1 | 100.0% |
| bosch-home.ua | 10 | 10 | 100.0% |
| bosch-siemens.com.ua | 3 | 3 | 100.0% |
| brain.com.ua | 3 | 3 | 100.0% |
| comfy.ua | 25 | 25 | 100.0% |
| davi.com.ua | 0 | 1 | 0.0% |
| dishwashermanuals.org | 3 | 3 | 100.0% |
| ek.ua | 12 | 12 | 100.0% |
| eldorado.ua | 53 | 53 | 100.0% |
| electrolux-spares.com.ua | 1 | 1 | 100.0% |
| electrone.com.ua | 0 | 2 | 0.0% |
| epicentrk.ua | 5 | 5 | 100.0% |
| foxtrot-api.evinent.site | 15 | 15 | 100.0% |
| foxtrot.com.ua | 12 | 12 | 100.0% |
| hotline.ua | 32 | 32 | 100.0% |
| icecat.biz | 1 | 1 | 100.0% |
| indesit.ua | 3 | 3 | 100.0% |
| itbox.ua | 2 | 2 | 100.0% |
| lg.com | 25 | 25 | 100.0% |
| localhost | 14 | 14 | 100.0% |
| luckylink.kiev.ua | 1 | 1 | 100.0% |
| luxhub.com.ua | 0 | 2 | 0.0% |
| manua.ls | 7 | 7 | 100.0% |
| manuals.plus | 0 | 1 | 0.0% |
| manualscat.com | 0 | 1 | 0.0% |
| manualslib.com | 0 | 10 | 0.0% |
| megahit.com.ua | 1 | 1 | 100.0% |
| notice-facile.com | 0 | 3 | 0.0% |
| prom.ua | 1 | 1 | 100.0% |
| rozetka.com.ua | 112 | 112 | 100.0% |
| samsung.com | 7 | 10 | 70.0% |
| samsungshop.com.ua | 3 | 3 | 100.0% |
| stls.store | 2 | 2 | 100.0% |
| stylus.ua | 1 | 1 | 100.0% |
| tehnomart.com | 1 | 1 | 100.0% |
| tehnostar.com.ua | 1 | 1 | 100.0% |
| tt.ua | 1 | 1 | 100.0% |
| ua.gorenje.com | 2 | 2 | 100.0% |
| vse.ua | 0 | 2 | 0.0% |
| whirlpool.com.ua | 11 | 11 | 100.0% |
| y.ua | 1 | 1 | 100.0% |

## Примітки прогону

- касета: data/eval/cassettes/2026-09-27T2358.jsonl.gz
- сумарна вартість прогону: $0.0000 (ліміт $2.0)

## Нотатки еталону

- EW6SN406WI: https://www.electrolux.ua/ua/laundry/laundry/washing-machines/front-loader-washing-machine/ew6s404wu2/: identity different (model_not_on_page)
- EW6SN406WI: https://www.electrolux.ua/ua/: identity different (model_not_on_page)
- EW6SN406WI: https://support.electrolux.ua/support/user-manuals: identity different (model_not_on_page)
- EW6SN406WI: https://catalogues.electrolux.ua/: identity different (model_not_on_page)
- EW6SN406WI: https://support.electrolux.ua/: identity different (model_not_on_page)
- EW6SN406WI: https://www.electrolux.ua/ua/laundry/laundry/washing-machines/compact-washing-machine/ew6s4r06w/: identity different (model_not_on_page)
- FFB 7038 BV UA: manufacturer page not found by discovery, site adapter or site search
- GA-B509SQKL: manufacturer page not found by discovery, site adapter or site search
- OMTWSE 61051 WK UA: no neighbouring models found by search, URL index or discovered pages
- RB38T600FSA/UA: https://www.samsung.com/ua/refrigerators/all-refrigerators/: identity different (model_not_on_page)
- RB38T600FSA/UA: https://www.samsung.com/ua/refrigerators/all-refrigerators/?msockid=1c47bd63e2c8660b0275aa82e3926749: identity different (model_not_on_page)
- RB38T600FSA/UA: https://www.samsung.com/ua/support/model/RB38T600FEL/UA/: identity different (model_not_on_page)
- RB38T600FSA/UA: manufacturer page found but no critical specs extracted
- SMS4HVI33E: https://www.bosch-home.ua/uk/mkt-category/p?em_c=p: identity different (model_not_on_page)
- SMS4HVI33E: https://www.bosch-home.ua/uk/servis/poshuk-zapchastyn: identity different (model_not_on_page)
- SMS4HVI33E: https://www.bosch-home.ua/uk/servis/instrukcii: identity different (model_not_on_page)
- SMS4HVI33E: https://www.bosch-home.ua/uk/productservice/SMS2HVI72E-40: identity different (model_not_on_page)
- SMS4HVI33E: https://www.bosch-home.ua/uk/mkt-category/multicooker?em_c=accessories: identity different (model_not_on_page)
- SMS4HVI33E: https://www.bosch-home.ua/uk/mkt-product/BHZPROKIT: identity different (model_not_on_page)
- SMS4IKC62T: no neighbouring models found by search, URL index or discovered pages
- WUE6512XAW: manufacturer page not found by discovery, site adapter or site search
- WW80T4020EE/UA: https://www.samsung.com/ua/support/downloadcenter/: identity different (model_not_on_page)
- WW80T4020EE/UA: https://www.samsung.com/ua/: identity different (model_not_on_page)
- WW80T4020EE/UA: manufacturer page found but no critical specs extracted
