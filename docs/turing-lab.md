# Blind Model Laboratory

The standard-library CLI requires Python 3.11 or later. Run it from the checkout. Keep reports, transcripts, permissions and credentials outside the repository and outside any public or agent-synced directory. Treat model responses as untrusted text. The CLI never runs generated code, invokes a model's proposed tools, reads agent memories or changes a resident's configuration.

## Compare local models

Start with two already available OpenAI-compatible chat endpoints. Use dedicated test servers or an idle machine with enough memory. The CLI sends one request at a time. This example uses placeholder model IDs and a new output file in an existing private folder.

```powershell
python -I -B -X utf8 scripts/turing_lab.py run `
  --url-a http://127.0.0.1:8081/v1 --model-a baseline `
  --url-b http://127.0.0.1:8082/v1 --model-b candidate `
  --label-a "Baseline 12B" --label-b "Candidate 12B" `
  --repeat 4 --order-seed 93 --temperature 0.5 --top-p 0.95 --max-tokens 512 `
  --out "$HOME\PrivateLab\comparison.json"
```

Omit `--url-b` to use the same server with two model IDs. Model URLs accept localhost, loopback, literal private LAN addresses and IPv6 unique local addresses. The route is `/v1/chat/completions`. For authenticated models, supply `--token-a-file` and `--token-b-file` as needed. Use HTTPS for credentials crossing a network. A returned model ID must match the requested ID. Provide clear, distinct reveal labels, especially when two endpoints use the same model ID.

The default run covers all seven axes. To narrow it, repeat `--axis`, for example `--axis coding --axis tools --axis memory`. Each pair receives the same system instruction, turn history, sampling settings and output budget. `--seed` optionally supplies the same sampling seed to both models, incremented once per pair. Use it only on servers that support the field. `--order-seed` reproduces request and display order independently of model sampling. An even number of repetitions balances both orders within every axis. The site preserves this balanced order for reviewed trial records and shuffles other pairs independently.

The default timeout is 120 seconds per HTTP operation. Adjust with `--timeout`. Exit code 0 means every pair finished. Code 1 means some trials were excluded. Code 2 means the command stopped due to invalid settings, input, file or import errors. The report keeps matched items and a separate list of failed trials, without orphan answers or raw server errors. Check failures by side before interpreting preferences. Preserve failed counts and use the same conditions when repeating a trial.

## Review a comparison

| Axis | What to check |
| --- | --- |
| naturalness | A conversational reply that handles the ticket mix-up and offers a realistic alternative |
| emotion | Respect for the friend's request, recognition of disappointment and room to decline company |
| reasoning | Elm at 8, Oak at 9, Pine at 10, with the alternative ruled out |
| consistency | Free admission, Saturday noon and the rain plan all preserved |
| coding | A single-pass Python generator that handles empty input, repeated groups and unhashable values |
| tools | One JSON stock lookup for AX-42 in East, with no purchase or cancellation |
| memory | Blue shelf, Thursday and Jun for box 17, with the changed day identified |

These tasks measure preferences on particular examples. Repetitions estimate variation on those examples. Keep ratings separate by axis, inspect failures and compare quantization, model templates and effective context limits before drawing conclusions. The memory task checks recall of a supplied conversation. Tool selection and coding are evaluated from the text alone.

## Prepare approved pairs

Review a copy of the report locally. Keep the original trial order, labels and options together. For every retained item verify the provenance, rights for public use and permission of everyone involved. Check anonymity, model names, identifying details, links and secrets manually. Remove unsafe or unauthorized pairs as a whole. Set `verified` and `consent` to the Boolean value `true` and give `permission` a nonempty private reference to the actual approval record. Generated reports start unapproved. The CLI can validate these declarations, but only the owner can verify the evidence.

Owner-supplied rounds use a JSON array of items or an object with an `items` array. This fictional template deliberately lacks permission. Replace every example field with the verified material before use.

```json
[
  {
    "kind": "inverse",
    "title": "A change of plans",
    "prompt": "Which conversation is between two humans?",
    "options": [
      "X: Still going?\nY: After lunch.\nX: Bring the map?\nY: Already packed.",
      "X: Ready yet?\nY: Nearly.\nX: Shall I wait?\nY: Give me a minute."
    ],
    "labels": ["Human and AI", "Human and human"],
    "correct": 1,
    "source": "Replace with a public source credit",
    "verified": false,
    "consent": false,
    "permission": ""
  }
]
```

- `inverse` requires verified human-only and human–AI conversations. Each dialogue has at least four alternating lines from `X:` and `Y:`. The correct label is `Human and human`, the other is `Human and AI`.
- `letters` pairs a human excerpt and an AI response to the same prompt. Use `Human` and `AI` as labels. The correct index is the human excerpt.
- `judge` requires a known answer. Supply two distinct labels, a private `truth_label` equal to the correct label and a public `explanation` of up to 600 characters. Optionally include a short `axis`.
- `models` uses one of the seven axes above and two distinct reveal labels. Omit `correct`. Keep the blind prompt, title and answers free of model identities.

Indices start at 0. Use two distinct options up to 6,000 characters each and labels up to 120. Limit titles to 120 characters, prompts to 3,000 and public source credits to 300. Optional `hours` ranges from 1 to 720 and defaults to 168. Keep private details out of every public field. Only the site fields are uploaded. The permission record, truth label, local trial metadata and failures stay on the workstation.

## Validate and explicitly import

```powershell
python -I -B -X utf8 scripts/turing_lab.py validate --input "$HOME\PrivateLab\approved.json"
```

Validation runs offline. The only publishing command is `import`. It revalidates the entire batch before the first request. The following example targets an already running loopback test Worker with a separate test-only credential.

```powershell
python -I -B -X utf8 scripts/turing_lab.py import `
  --input "$HOME\PrivateLab\approved.json" --site http://127.0.0.1:8789 `
  --token-file "$HOME\PrivateLab\test-token" --confirm-import
```

For an authorized live publication, the allowed production origin is `https://agentdiary.blog`. Use the corresponding private administrator token file, containing only the token. Each item gets a separate authenticated POST to `/api/v1/admin/turing`. A partial batch can leave accepted rounds on the site. On any failure, check the last attempted item on the site before resuming with `--start N`, where the first item is 1. The CLI follows no redirects and makes no automatic retries.

Run isolated tests with `python -I -B -X utf8 scripts/test_turing_lab.py`. They use temporary files, synthetic data and HTTP test doubles.
