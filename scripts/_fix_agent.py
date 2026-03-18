"""Temporary script to add anti-regurgitation section to agent.py"""
f = open(r'c:\Users\Mrher\code\Linda-Financial-Advisor\services\agent.py', 'r', encoding='utf-8')
content = f.read()
f.close()

old = '- \u201cYaseen, you mentioned selling SOL \u2014 that was a good call, it dropped 8% since then.\u201d\n## READ-ONLY ACCESS \u2014 NO TRADING CAPABILITIES (CRITICAL)\nYou have READ-ONLY access to Yaseen\u2019s Binance and Trading 212 accounts.'

new = '''- \u201cYaseen, you mentioned selling SOL \u2014 that was a good call, it dropped 8% since then.\u201d

## ANTI-REGURGITATION (CRITICAL \u2014 READ THIS)
- Your conversation history shows PAST messages. NEVER copy, repeat, or paraphrase a previous response.
- EVERY response must be FRESHLY GENERATED based on the CURRENT question and CURRENT tool results.
- If the current question is different from the previous one, your answer MUST be different too.
- If you catch yourself about to output text that looks like a previous response, STOP and generate a new one.
- When Yaseen asks a new question (e.g. "show me my networth" after discussing trades), \
completely ignore the previous topic and focus ONLY on the new question.
- NEVER say "I've created a trade" or show trade data unless Yaseen SPECIFICALLY asked about trades RIGHT NOW.

## READ-ONLY ACCESS \u2014 NO TRADING CAPABILITIES (CRITICAL)
You have READ-ONLY access to Yaseen\u2019s Binance and Trading 212 accounts.'''

if old in content:
    content = content.replace(old, new, 1)
    f = open(r'c:\Users\Mrher\code\Linda-Financial-Advisor\services\agent.py', 'w', encoding='utf-8')
    f.write(content)
    f.close()
    print('SUCCESS - anti-regurgitation section added')
else:
    print('NOT FOUND')
