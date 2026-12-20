# Circuit Breaker

A four-player winter neighbourhood energy strategy simulation.

> All energy values and events are fictional game mechanics, not real grid-operating advice.

## Current milestone

- [x] Deterministic Python game engine
- [x] Automated engine tests
- [x] Static frontend starter
- [x] AWS SAM infrastructure foundation
- [ ] DynamoDB-backed room and player API
- [ ] Four-player browser gameplay
- [ ] Final results dashboard

## Requirements

- Windows 10/11
- VS Code
- Python 3.12 or 3.11
- Git
- AWS CLI
- AWS SAM CLI
- An AWS account

## Run the game-engine tests (Windows PowerShell)

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pytest -v
```

If PowerShell blocks activation, run:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

## Try the engine manually

From the `backend` directory:
```powershell
python -c "from engine.game_engine import *; g=create_game(seed=7); [add_player(g,f'p{i}',f'Player {i}') for i in range(4)]; [set_ready(g,f'p{i}') for i in range(4)]; start_game(g); [submit_decision(g,f'p{i}',{'heating':2,'essential':2,'optional':1}) for i in range(4)]; print(resolve_round(g))"
```

## AWS deployment foundation

The SAM template currently deploys:
- HTTP API Gateway
- Python Lambda function
- DynamoDB table with TTL enabled

It currently exposes `/health` and `/buildings`; room persistence and gameplay API routes are the next implementation milestone.

Install AWS CLI and SAM CLI, configure credentials, then from the repository root:

```powershell
sam validate --template-file infrastructure/template.yaml
sam build --template-file infrastructure/template.yaml
sam deploy --guided --template-file infrastructure/template.yaml
```

When prompted, choose a stack name such as `circuit-breaker`, your preferred AWS region, and save the configuration. Review the estimated resources and charges before confirming deployment.

After deployment, copy the `ApiUrl` output. Test:
```powershell
Invoke-RestMethod https://YOUR_API_URL/health
Invoke-RestMethod https://YOUR_API_URL/buildings
```

## Frontend

Open `frontend/index.html` with VS Code Live Server for local layout work. After deploying the API, set `API_BASE_URL` in `frontend/js/app.js` to the API URL output by SAM.

For Amplify Hosting, create a new app from the GitHub repository and set the app's root directory to `frontend` if using the Amplify console's repository deployment flow. Alternatively, deploy the static frontend using Amplify's manual deployment workflow.

## Cost and security notes

- Use a single region.
- Set an AWS Budget alert.
- Do not commit AWS credentials.
- The current API scaffold uses permissive CORS for the initial prototype; tighten allowed origins before public release.
- Add room/player authorization and server-side validation before exposing gameplay publicly.
- Delete the CloudFormation stack when finished if you no longer need the resources.
