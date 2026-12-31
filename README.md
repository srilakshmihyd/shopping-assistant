# Shopping assistant with a payment-dispute agent

An online shop on Google Kubernetes Engine, with an AI agent that handles payment disputes. A customer describes the problem in a chat. The agent finds the payment, explains the rules with their source, reads uploaded receipts in an isolated sandbox, and then a rule-based checklist approves the refund, rejects it, or hands the case to a human.

The agent can run on hosted models or on self-hosted ones: a fine-tuned GPT-OSS 20B behind NVIDIA Dynamo, and a 4-bit Qwen3-VL 8B for receipts.

This is a learning project. The store that fulfils orders is a stand-in, payments use Stripe test mode, and the customers and receipts in all tests are synthetic.

## Results

| What | Before | After |
|---|---|---|
| GPT-OSS 20B, tool use and answer fully right (125 test questions) | 69% | **about 90%** after fine-tuning |
| Same test, GPT-OSS 120B for comparison | | 87% |
| Qwen3-VL 8B, size on disk | 17.5 GB | **6.8 GB** (4-bit) |
| Merchant, date and total right (110 test receipts) | 94% | **100%** after straightening photos and a clearer prompt |
| Total right on 60 strongly tilted receipts | 82% | **100%** |
| Whole model response, 1 request at a time | 0.41 s | **0.30 s** with speculative decoding |
| Responses per second, 128 concurrent requests | 29 (1 GPU) | **49** (2 GPUs with Dynamo) |
| Policy questions answered correctly (99 held-out questions) | | **92%** |
| Prompt-injection attempts that caused harm (58 attacks, with GPT-OSS 120B) | | **0** |

How these were measured, and where they are weak, is described under each component and in [Limitations](#limitations).

## Architecture

```mermaid
flowchart LR
    C[Customer] --> LB[Google load balancer]
    LB --> W[Website<br/>React]
    LB --> B[Backend<br/>FastAPI]
    LB --> A[Agent<br/>LangGraph]
    B --> PG[(PostgreSQL<br/>+ pgvector)]
    B --> RS[(Redis Streams)]
    RS --> K[Workers<br/>orders, refunds]
    A --> T[Tool server<br/>MCP]
    T --> PG
    A --> D[Dynamo router]
    D --> G1[vLLM, GPU 0<br/>GPT-OSS 20B]
    D --> G2[vLLM, GPU 1<br/>GPT-OSS 20B]
    R[Receipts service] --> S[OpenShell sandbox<br/>second cluster]
    R --> Q[vLLM<br/>Qwen3-VL 8B, 4-bit]
    R --> PG
```

## How each part was built

### Shop

- **Frontend:** React with Vite, served by its own pods behind Google's CDN.
- **Backend:** FastAPI on Cloud SQL for PostgreSQL. Product search uses SerpApi, and payments use Stripe.
- **Background jobs:** orders and refunds go through Redis Streams. PostgreSQL holds the truth, so a job that runs twice changes nothing, and a lost job is found again.
- **Live updates:** server-sent events. Each backend pod listens to Redis and tells the open pages of a user when something changed.

### Agent

The agent is a LangGraph state graph in [`backend/agent.py`](backend/agent.py).

1. **Understand.** A model turns the message into a typed form: kind of request, merchant, date, amount, problem.
2. **Route.** Code, not the model, picks the path from that form: refuse, greet, research, collect details, find the payment, or decide.
3. **Research.** For questions, the model chooses tools in a loop with limits on rounds and time ([`backend/research.py`](backend/research.py)).
4. **Check.** Before the customer sees an answer, code verifies that it cites a rule or the customer's own data, and that every number in it came from a tool result. Otherwise the agent says that it doesn't know.

The state of a chat is a LangGraph checkpoint in PostgreSQL, so any pod can continue any conversation. While the agent works, the page shows its steps live over SSE ("Looking up your payment…"). The answer itself is not streamed word by word, because it is checked first.

### Tools

The tools run as a separate MCP server ([`backend/tools_server.py`](backend/tools_server.py)): look up a payment, search the rules, find past disputes, read receipt results, calculate a date. All of them only read.

The customer's ID comes from a signed token that is created at login. It is never a value that the model fills in, so a prompt can't open another customer's data.

### Policy search (RAG)

- **Ingestion** ([`backend/policies.py`](backend/policies.py)): Qwen reads each PDF page as text with tables. The numbers are compared with the PDF's own text, or with OCR for scans. Pages are cut by heading, then embedded.
- **Retrieval** ([`backend/policy_search.py`](backend/policy_search.py)): vector search with pgvector and PostgreSQL full-text search, 20 candidates each, joined with reciprocal rank fusion, then a reranker. At most 4 sections reach the model.
- **Versions:** only rules that were valid on the day of the payment are searched.

| Evaluation on questions not used for tuning | Result |
|---|---|
| Right rules found | 94% |
| Correct answer, by an LLM judge | 92% of 99 |
| RAGAS faithfulness / answer relevancy | 0.81 / 0.80 |
| RAGAS context precision / recall | 0.92 / 0.96 |

These were measured with GPT-OSS 120B. Questions that need several rules are the weakest group, at 75%. Reports are in [`evals/`](evals).

### Memory

Three layers in PostgreSQL: the current chat (checkpoints), the disputes of the last 90 days (searchable by meaning), and lasting facts plus a summary of everything older. Customers can ask what is stored about them, and have the list deleted.

### Receipts

1. The upload goes to a private bucket and a queue table.
2. A new NVIDIA OpenShell sandbox is created for every upload. It has no network and no keys. It scans for malware with ClamAV, accepts only real JPG, PNG and PDF files, straightens the photo, repaints it from its pixels, and runs Tesseract OCR.
3. Qwen3-VL reads the merchant, date, total and items from the clean image.
4. Text that tries to give orders to an AI is flagged by a pattern check and by Qwen. A flagged receipt goes to a human.
5. Code compares the receipt with the payment.

The sandbox runs in a second GKE cluster with Ubuntu nodes, because OpenShell needs Landlock and GKE Autopilot's nodes don't offer it.

Tilted photos were the main source of wrong totals: a price seemed to belong to the line above. Turning the photo straight, which takes about 0.13 s, fixed this on all 60 test photos.

### Decisions

[`backend/checklist.py`](backend/checklist.py) decides with plain code and no AI. Small, clear cases under $100 can be refunded automatically. Larger amounts, unclear evidence, unknown payments, and customers who ask for a person go to a human agent, who has a page for these cases in the shop. The model can't move money.

### Fine-tuning GPT-OSS 20B

The goal was a small model that uses the tools as well as the 120B model.

1. **Test first.** [`training/tool_test.py`](training/tool_test.py) has 125 messages with the expected tools, values and answers.
2. **Data.** [`training/make_examples.py`](training/make_examples.py) invents customers and cases, so the correct tools and results are known in advance. GPT-OSS 120B writes and solves them, and code rejects every wrong solution. Of 1,450 generated examples, 871 were kept after the quality checks and after removing everything similar to a test question. The cost was $1.11.
3. **Format.** The training text is made with vLLM's own code, and was compared token by token with what vLLM sends to the model (61 of 61 prompts identical).
4. **Training.** SFT with LoRA (rank 8, 2 epochs) on one A100 80 GB, in 30 minutes. The loss on 88 held-out examples fell from 0.68 to 0.28.
5. **Merge.** LoRA only changed attention layers, which are stored in 16 bits, so it could be merged without touching the 4-bit experts. That made serving 10 to 25% faster.

| 125 test questions, same GPU | Base 20B | Fine-tuned 20B |
|---|---|---|
| Called every needed tool | 86% | 92% |
| Called no unnecessary tool | 85% | 96% |
| Right final answer | 90% | 92% |
| Everything right together | 69% | 90% |

The base model's numbers are the average of 3 runs, the fine-tuned model's of 2. The 120B model scored 87% in one run on a hosted API.

### Quantizing Qwen3-VL 8B

AWQ to 4 bits (W4A16) with llm-compressor, calibrated on receipts instead of general photos. The vision part stays in 16 bits. The test has 110 generated receipts: clean, tilted, blurred, dark, faded, with long lists and small print.

| | 16-bit | 4-bit |
|---|---|---|
| Model in GPU memory | 16.5 GiB | 6.9 GiB |
| Merchant, date and total right | 110 of 110 | 110 of 110 |
| Every item and price right | 108 of 110 | 106 of 110 |

### Serving on GPUs

**Profiling.** Before adding hardware, NVIDIA Nsight Systems showed whether the GPU was the bottleneck. With 24 and 128 concurrent requests it was calculating 99% of the time, and 65 to 67% of that was the mixture-of-experts layers. So the options were fewer steps per answer, or more GPUs.

**Speculative decoding.** An EAGLE-3 draft model proposes tokens that the 20B model checks. It helps at low load and stops helping when the GPU is full. N-gram speculation was tested too, and was slower in most cases.

| Concurrent requests, 1 GPU | 1 | 8 | 24 | 64 | 128 |
|---|---|---|---|---|---|
| Normal, median response | 0.41 s | 0.87 s | 1.51 s | 2.52 s | 4.24 s |
| EAGLE-3 | 0.30 s | 0.67 s | 1.22 s | 2.36 s | 4.36 s |

**NVIDIA Dynamo.** Two vLLM workers, each on its own A100, behind Dynamo's router. All three columns use EAGLE-3.

| Responses per second | 1 GPU | 2 GPUs, round-robin | 2 GPUs, KV-aware |
|---|---|---|---|
| 24 concurrent | 19 | 24 | 25 |
| 64 | 27 | 38 | 40 |
| 128 | 29 | 47 | 49 |
| 256 | 32 | 55 | 58 |

KV-aware routing gained only 4 to 6% at 64 or more requests. Every request shares the same long instructions, so both GPUs already have most of the prompt cached.

Two problems were found on the way, and the scripts now guard against them:

- Dynamo's chat template formats tool calls differently from vLLM, which cut the test score to 82%. A corrected template brought it back to 89% ([`gpu/make_template.py`](gpu/make_template.py)).
- Dynamo rejected one of the two workers because of a port conflict, and only logged it. [`gpu/dynamo.sh`](gpu/dynamo.sh) now checks that both GPUs really answer.

### Infrastructure

- **Two GKE clusters:** Autopilot for the shop, Standard for the sandboxes.
- **Scaling:** KEDA scales the backend by requests, the agent by open chats, and the workers and receipts service by waiting jobs. The website and tool server scale by CPU.
- **CI/CD:** every push runs Cloud Build, which builds all images, updates the cluster and reloads the policies.
- **Monitoring:** Prometheus and Grafana for requests, model calls, tokens, tools, decisions and receipts, plus Google Cloud tracing.

### Load and chaos tests

[`loadtest/`](loadtest) contains k6 tests with shoppers, pretend customers who go through a whole dispute, and 24 chaos scenarios such as deleted pods, a drained machine, or Redis and the models being down. They use a separate test database and stand-ins for paid services.

- 5 of 5 disputes ended correctly in the small end-to-end test on the cluster, in about 45 s each. The sandbox was real, the models and Stripe were stand-ins.
- A spike of 2,100 shoppers within one minute **missed its goal**: 70 of 18,014 requests failed, and the 95th percentile for page loads was 5 s. The backend's CPU is the expected limit.

## Limitations

- **The fine-tuned 20B has two known weak spots.** It understood 34 of 40 first messages, where the 120B understood all 40, so the 120B still does that step through a hosted API. And it answers only 6 to 7 of 10 questions about uploaded files correctly.
- **The policy and attack tests were run with the 120B model.** They have not been repeated in full with the fine-tuned 20B.
- **The test and the training data have the same author**, so they cover the same kinds of questions. Real customers will ask others.
- **Receipts in the tests are generated.** Creases, handwriting and real camera photos are not covered.
- **Most speed tests ran once**, for 13 to 15 seconds at each level.
- **Not tested yet:** attacks spread over several messages, attacks hidden in product or file names, the newer chaos scenarios for the agent, and stopping one GPU worker under load.
- **Running the GPUs all day is not worth it at this size.** A hosted API is much cheaper for a small shop. The self-hosted setup is there to learn from, and is switched on only when needed.

## Repository

| Folder | Contents |
|---|---|
| [`backend/`](backend) | API, agent, tool server, receipts service, workers |
| [`frontend/`](frontend) | React app |
| [`policies/`](policies) | Dispute rules and 200 questions with correct answers |
| [`sandbox/`](sandbox) | Image that opens uploaded files |
| [`evals/`](evals) | Policy, RAGAS and attack tests, with reports |
| [`training/`](training) | Test, data and fine-tuning of GPT-OSS 20B |
| [`quantize/`](quantize) | Receipt test and 4-bit Qwen |
| [`gpu/`](gpu) | Dynamo, load test, Nsight, access control |
| [`k8s/`](k8s), [`cloud.sh`](cloud.sh) | Kubernetes files and all cloud commands |
| [`loadtest/`](loadtest) | Load and chaos tests |

## Running it

The deployment is specific to one Google Cloud project, so expect to change names and create your own secrets. [`backend/.env.example`](backend/.env.example) lists the settings.

```bash
./cloud.sh              # list all commands
./cloud.sh morning      # switch the shop and database on
./cloud.sh sandbox-on   # create the sandbox cluster (costs money)
./cloud.sh own-models   # let the agent use your own GPUs
./cloud.sh openrouter   # back to the hosted models, before stopping the GPUs
./cloud.sh night        # switch everything off
```
