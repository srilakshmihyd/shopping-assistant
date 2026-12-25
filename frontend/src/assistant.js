// Works out what the user wants to buy and their budget.
// This is still simple text matching, not AI.

const AMOUNT = String.raw`\$?\s*(\d[\d,]*(?:\.\d+)?)\s*(?:dollars?|usd|bucks)?`

// Ways people write a budget, tried in this order.
const BUDGET_PATTERNS = [
  new RegExp(String.raw`(?:my\s+)?(?:max(?:imum)?\s+)?budget\s*(?:is|of|:)?\s*(?:under|around|about)?\s*${AMOUNT}`, 'i'),
  new RegExp(String.raw`\b(?:under|below|within|up to|less than|max(?:imum)?|at most)\s*${AMOUNT}`, 'i'),
  /(?:\bfor\s+|\baround\s+|\babout\s+)?\$\s*(\d[\d,]*(?:\.\d+)?)/i,
  /(?:\bfor\s+)?(\d[\d,]*(?:\.\d+)?)\s*(?:dollars?|usd|bucks)\b/i,
  /^\s*(?:make it|try)?\s*(\d[\d,]*(?:\.\d+)?)\s*$/i, // just a number
]

const POLITE_START =
  /^(?:(?:hi|hello|hey|please|i|i'm|im|am|we|want|need|would|like|to|buy|get|find|show|search|looking|look|for|me|can|could|you|a|an|some|the)\b[\s,]*)+/i

export function understand(text, previous) {
  let budget = null
  let query = text.replaceAll('’', "'")

  for (const pattern of BUDGET_PATTERNS) {
    const match = query.match(pattern)
    if (match) {
      budget = Number(match[1].replaceAll(',', ''))
      query = query.replace(match[0], ' ')
      break
    }
  }

  query = query
    .trim()
    .replace(POLITE_START, '')
    .replace(/[\s.,!?;:]+$/, '')
    .replace(/\s+(?:with|and|for|at|is)$/i, '')
    .replace(/\s+/g, ' ')
    .slice(0, 100)

  // "make it $60" or "80" changes only the budget. A new product needs a new budget.
  const onlyBudget = budget !== null && /^(?:make it|try|ok|it's|is|now|instead|\s)*$/i.test(query)
  return onlyBudget ? { query: previous.query, budget } : { query, budget }
}
