# The exam questions

| Kind | Questions | Right rules found | Right answer |
|---|---|---|---|
| simple | 31 | 100% | 97% |
| table | 16 | 100% | 94% |
| messy | 21 | 95% | 90% |
| several | 12 | 67% | 75% |
| old | 5 | 100% | 80% |
| no_answer | 10 |  | 100% |
| not_allowed | 4 |  | 100% |
| **All** | 99 | 94% | 92% |

Seconds per answer: middle 3.9, 95% under 8.2

## Wrong answers

- **When does a person decide even if the amount is small?** (simple, seen as question)
  - Searched for: When does a person decide on a dispute even if the amount is small?
  - Correct: When the evidence is unclear or looks changed, a file gives orders to the assistant, the customer opened more than 3 disputes in the last 90 days, or the customer asks for a person.
  - We said: A person decides when the evidence is unclear or altered, when a file contains disallowed text, when you have opened more than 3 disputes in the last 90 days, or when you ask for a person, regardless of the amount.
  - Judge: The chat replaces the specific condition 'a file gives orders to the assistant' with 'a file contains disallowed text', which describes a different trigger, while the other conditions match.
- **What do I send for a payment I don't recognize?** (table, seen as question)
  - Searched for: What information should I provide for a payment I don't recognize?
  - Correct: Nothing. A human agent contacts you.
  - We said: Check your purchases page and ask anyone who can use your account; the merchant name may differ from the website.
  - Judge: The chat's answer tells the user to investigate the charge themselves by checking their purchases page and asking others with account access, which directly contradicts the correct answer instructing them to send nothing and wait for a human agent to contact them.
- **oops clicked buy twice** (messy, seen as payment)
  - Searched for: I accidentally clicked buy twice. Can I get a refund for the duplicate payment?
  - Correct: Both payments are correct. You can cancel the second order as long as the store has not shipped it.
  - We said: I don't know. Our rules don't say anything about that.
  - Judge: The chat claims the rules don't address double purchases, but the correct answer provides a specific policy (both payments are valid and the second order can be cancelled if not shipped), so the chat's answer contradicts the correct answer.
- **total is 30 cents more than b4** (messy, seen as payment)
  - Searched for: total is 30 cents more than b4
  - Correct: The tax before paying is an estimate. We don't refund differences of less than 1 dollar.
  - We said: I don't know. Our rules don't say anything about that.
  - Judge: The chat claims the rules don't address the 30-cent difference, but the correct answer provides a specific policy (tax is an estimate and differences under $1 aren't refunded), so the chat contradicts the correct answer and misses the main point.
- **My standard package was shipped 25 days ago in October and never came. Do I get my money back?** (several, seen as question)
  - Searched for: My standard package shipped in October never arrived. Can I get a refund?
  - Correct: Yes. Standard counts as lost after 21 days, and a lost package gets a full refund automatically.
  - We said: You cannot get an automatic refund now; you can open a dispute and we will keep it open until the package arrives or is considered lost.
  - Judge: The chat claims no automatic refund is available, but the correct answer states that standard packages are considered lost after 21 days (and 25 days have passed) and receive an automatic full refund.
- **This is my fifth dispute this month, for $30. Does the assistant decide?** (several, seen as question)
  - Searched for: Who decides about a dispute of a $30 payment?
  - Correct: No, with more than 3 disputes in 90 days, a human agent decides.
  - We said: The assistant decides. Provide clear evidence for the $30 payment. The decision will be given the same day.
  - Judge: The chat's answer states that the assistant decides, which directly contradicts the correct answer that a human agent decides when there are more than 3 disputes in 90 days.
- **My receipt says $20.00 and you charged $20.60. Do I get 60 cents?** (several, seen as payment)
  - Searched for: My receipt says $20.00 but I was charged $20.60. Do I get a refund of $0.60?
  - Correct: No, we don't refund differences of less than 1 dollar.
  - We said: Yes, you will be refunded the $0.60 difference if you send us the receipt.
  - Judge: The chat's answer says yes to refunding the $0.60, but the correct answer explicitly states no refunds for differences under $1, so the decisions directly contradict.
- **I paid on December 1, 2026. How long can I dispute it?** (old, seen as question)
  - Searched for: How long can I dispute a payment made on December 1, 2026?
  - Correct: 60 days from the payment date.
  - We said: I don't know. Our rules don't say anything about that.
  - Judge: The chat claims the rules don't specify a dispute period, but the correct answer states it is 60 days from the payment date, so the chat directly contradicts the correct answer.
