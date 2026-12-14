"""Customer-approved English replies. Keep the shipment request shared across products."""

from pathlib import Path

ADDRESS = (Path(__file__).resolve().parents[1] / "knowledge" / "replacement_shipping_request.txt").read_text(encoding="utf-8").strip()

DIRECT = """Dear Customer,

We sincerely apologize for the inconvenience this issue has caused you. Please rest assured that we will gladly arrange a replacement if there is a quality defect within the warranty period.

To help us identify the root cause and resolve this quickly, we suggest testing each light one by one by connecting it directly to the transformer to check if it works properly. If the light turns on, please check for loose wiring connections. If it still fails to light up when connected directly to the transformer, we will send you replacement path light bulbs.

Also, could you share some photos or a short video showing the current condition? If possible, please tell us whether anything unusual happened before the problem started. This will greatly help our technical team diagnose the issue and support our product improvement.

Thank you very much for your patience and assistance during troubleshooting.

Please feel free to contact us anytime if you have further questions or concerns.

Best regards,
Linda"""

SWAP = """We suggest that you swap the positions of the wires in the two areas to determine if it is a problem with the transformer or the lights and wires.
If the original location still cannot work, it means it is a problem with the transformer."""

ZONE_TEST = """Dear Customer,
I sincerely apologize for any inconvenience caused to you.
We recommend holding down the "Enter" key for 3 to 5 seconds to restore factory settings.
1. We suggest you cover the photocell sensor and disconnect the low-voltage wire. Connect a low-voltage light to the transformer.
2. We suggest you set the transformer to on mode
3. If the low-voltage light does not illuminate, the transformer needs to be replaced. We would greatly appreciate it if you could record a video of this process.
You can test several low voltage lights separately. Please test in the faulty area.
Please let us know your test results.
Looking forward to your reply.
Have a nice day.
Best wishes,
Linda"""

NIGHT = """Dear Customer,

We sincerely apologize for the inconvenience you have experienced with your product.

Since the item damaged, we would like to offer you a full refund as a warranty resolution. Would this be acceptable to you?

If you prefer, you may also purchase a replacement unit directly from the product page below, and the new item will be covered by the warranty from the date of your new purchase:

https://www.amazon.com/dp/B0FT2R4RZ5?th=1

Please let us know which option you would like to proceed with, and we will assist you accordingly.

Thank you for your understanding.
Have a nice day!

Best wishes,
Linda"""

ALL_DARK = """Dear customer,
I sincerely apologize for any inconvenience caused to you.
Could you confirm the total wattage of the lights on this transformer? Please note that the total wattage of the light cannot exceed 80% of the total wattage of the transformer.
Please troubleshoot according to the following methods, and please let us know your test results.
1. We recommend holding down the "Enter" key for 3 to 5 seconds to restore factory settings. After plugging in the power, press the circuit breaker in.
2. Please disconnect the remaining components from the transformer, including low-voltage wires and photocell sensors.
We suggest setting the transformer to manual on/off mode or test mode.
Note: Manual on/off mode: Press the up key to turn on the light. After pressing the up key, observe if the circuit breaker trips.
If the transformer does not trip when a single light is connected, the transformer and light are working properly.
Have a good day.
Best wishes,
Bob"""

def linda(message):
    return f"Dear Customer,\n\n{message}\n\nBest regards,\nLinda"

REPLIES = {
    "all_dark_power": linda("What is the total wattage of the lights connected to this transformer?"),
    "all_dark_result": linda("With a single low-voltage light connected to the transformer in manual ON mode, does the light turn on, and does the circuit breaker trip?"),
    "direct_result": linda("When you connected the affected light directly to the transformer, did it turn on?"),
    "await_test": linda("Thank you for the update. Please let us know the test result after changing the bulbs to LED."),
    "clarify": linda("Is one light affected, are several lights on the same line affected, or are all the lights out? Does this happen all the time or only in automatic mode at night?"),
    "direct": DIRECT, "swap": SWAP, "zone_test": ZONE_TEST, "night": NIGHT, "all_dark": ALL_DARK,
    "replacement": ADDRESS,
    "shipping_received": linda("Thank you for providing your shipping details. We have the information we need for your replacement."),
    "wiring": linda("Thank you for testing the light. Since it turns on when connected directly to the transformer, please check for loose wiring connections on the affected line."),
    "single_test": linda("Thank you for trying a single light. If you have already tested a light you know works on this output, please tell us the result. Otherwise, could you try one known-working low-voltage light on the same output?"),
    "refund_accepted": linda("Thank you for confirming that you would like the full warranty refund."),
    "repurchase": linda("You can purchase the new unit here: https://www.amazon.com/dp/B0FT2R4RZ5?th=1. Its warranty starts on the date of your new purchase."),
    "resolved": linda("Thank you for confirming that the lights are working again. Please let us know if you need any further assistance."),
    "order": linda("Could you please send us your order number?"),
}

