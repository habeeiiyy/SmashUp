# SmashUp – Company Intelligence Platform

SmashUp is a company intelligence platform designed to collect, enrich, organize, and explore structured information about companies.

The goal is to transform a simple company name into a structured company profile using automated research, data enrichment, and background processing.

## Project Vision

Finding reliable information about a company often requires searching across multiple websites and manually organizing the results.

SmashUp aims to simplify this process by providing a centralized platform where users can discover company information through automated enrichment.

## Core Features

- **Company Search:** Search and explore company profiles.
- **Company Enrichment:** Automatically collect and structure company information.
- **Company Profiles:** Store enriched company data in a centralized directory.
- **Saved Companies:** Allow users to bookmark companies independently.
- **Background Processing:** Execute enrichment tasks asynchronously.
- **Source Tracking:** Maintain information about where collected data comes from.
- **Job Tracking:** Monitor enrichment progress and execution status.

## Architecture

SmashUp follows a service-oriented architecture:

| Component | Responsibility |
|---|---|
| React | Frontend and user interface |
| Django REST Framework | Authentication, API, company management, and job coordination |
| FastAPI | Company research and data enrichment service |
| Celery | Background task execution |
| RabbitMQ | Message broker |
| PostgreSQL | Persistent database |

### Planned Workflow

1. User submits a company name through React.
2. Django validates the request and creates an enrichment job.
3. Celery receives the background task through RabbitMQ.
4. The worker communicates with the FastAPI research service.
5. Research results are validated and structured.
6. Enriched information is stored in PostgreSQL.
7. Users can explore and save the resulting company profile.

## Technology Stack

**Frontend**
- React
- JavaScript
- CSS / Bootstrap

**Backend**
- Python
- Django
- Django REST Framework
- FastAPI
- Celery

**Database & Infrastructure**
- PostgreSQL
- RabbitMQ

## Development Status

<badge>Under Active Development</badge>

SmashUp is currently being developed incrementally.

Current priorities:
- Backend authorization and data-access control.
- Reliable Celery task execution.
- Database concurrency and data consistency.
- Idempotent enrichment operations.
- Automated backend testing.
- FastAPI research service integration.

Some features and architectural components are still being implemented.

## Project Structure

```text
SmashUp/
├── backend/
│   ├── companies/
│   ├── config/
│   └── ...
├── frontend/
│   └── ...
└── README.md
```

*The structure may evolve as development progresses.*

## System Architecture
```mermaid
graph TD
    subgraph "Company Enrichment Workflow"
        direction TB
        REACT[React] -->|HTTPS / REST| DJANGO[Django]
        REACT -->|Poll job status| DJANGO
        DJANGO -.->|Return Job ID & status JSON| REACT

        DJANGO -->|ORM queries| PGSQL[(PostgreSQL)]
        PGSQL -.->|Query results| DJANGO

        DJANGO -->|Enqueue task| RABBITMQ[(RabbitMQ)]
        RABBITMQ -->|Deliver task| CELERY[Celery Worker]

        CELERY -->|Internal HTTP request| FASTAPI[FastAPI]
        FASTAPI -->|Research / API calls| EXTERNAL[External services]
        EXTERNAL -.->|Raw data & LLM output| FASTAPI
        FASTAPI -.->|Structured JSON result| CELERY

        CELERY -->|Save result and update job| PGSQL
    end

    classDef external fill:#f9f,stroke:#333,stroke-width:2px
    classDef db fill:#bbf,stroke:#333,stroke-width:2px
    classDef api fill:#bfb,stroke:#333,stroke-width:2px
    classDef worker fill:#fdb,stroke:#333,stroke-width:2px
    class EXTERNAL external
    class PGSQL,RABBITMQ db
    class FASTAPI,DJANGO api
    class CELERY worker
```
## Company enrichment Workflow
```mermaid
flowchart TD
    A((START)) --> B["User submits company name"]
    B --> C["Django validates authentication and request"]
    C --> D{"Valid request?"}

    D -- NO --> E["Return HTTP error to React"]
    E --> END((END))

    D -- YES --> F["Create EnrichmentJob: PENDING"]
    F --> G["Enqueue task in RabbitMQ"]
    G --> H["Return Job ID to React"]

    H --> I["Celery Worker receives task"]
    I --> J["Set job status: RUNNING"]
    J --> K["Worker calls FastAPI"]

    K --> L["Research company and discover official careers sources"]
    L --> M["Extract company profile and job listings"]

    M --> N["Validate company data and source evidence"]
    N --> O{"Minimum viable profile available?"}

    O -- NO --> P{"Retry attempts remaining?"}
    P -- YES --> Q["Retry failed research operation"]
    Q --> L
    P -- NO --> R["Mark job FAILED"]
    R --> STATUS["React polls Django"]
    
    O -- YES --> S["Validate job listings independently"]
    S --> T["Discard unverified job listings"]
    T --> U["Save verified data using DB transaction"]
    U --> V{"Expected enrichment sections complete?"}

    V -- YES --> W["Mark job COMPLETED"]
    V -- NO --> X["Mark job COMPLETED_PARTIAL"]

    W --> STATUS
    X --> STATUS

    STATUS --> Y{"Job status?"}
    Y -- PENDING --> Z["Show waiting"]
    Y -- RUNNING --> AA["Show research progress"]
    Y -- COMPLETED --> AB["Display complete profile"]
    Y -- COMPLETED_PARTIAL --> AC["Display available data and missing sections"]
    Y -- FAILED --> AD["Display failure and retry option"]

    Z --> STATUS
    AA --> STATUS
    AB --> END
    AC --> END
    AD --> END

    classDef startend fill:#e2e8f0,stroke:#334155,stroke-width:2px,color:#0f172a
    classDef frontend fill:#dbeafe,stroke:#1d4ed8,stroke-width:2px,color:#0f172a
    classDef backend fill:#dcfce7,stroke:#15803d,stroke-width:2px,color:#0f172a
    classDef worker fill:#fef3c7,stroke:#b45309,stroke-width:2px,color:#0f172a
    classDef decision fill:#f3e8ff,stroke:#7e22ce,stroke-width:2px,color:#0f172a
    classDef success fill:#bbf7d0,stroke:#166534,stroke-width:2px,color:#0f172a
    classDef partial fill:#fde68a,stroke:#d97706,stroke-width:2px,color:#0f172a
    classDef error fill:#fecaca,stroke:#b91c1c,stroke-width:2px,color:#0f172a

    class A,END startend
    class B,H,STATUS,Z,AA frontend
    class C,F,G,U backend
    class I,J,K,L,M,N,S,T worker
    class D,O,P,V,Y decision
    class W,AB success
    class X,AC partial
    class E,Q,R,AD error
```
## Database Architecture

```mermaid
erDiagram
    USER ||--o{ ENRICHMENT_JOB : "creates"
    USER ||--o{ USER_COMPANY : "saves"
    COMPANY ||--o{ ENRICHMENT_JOB : "tracked_by"
    COMPANY ||--o{ COMPANY_SOURCE : "evidenced_by"
    COMPANY ||--o{ JOB_LISTING : "has"
    COMPANY ||--o{ USER_COMPANY : "saved_in"
    ENRICHMENT_JOB ||--o{ COMPANY_SOURCE : "discovered_by"
    ENRICHMENT_JOB ||--o{ JOB_LISTING : "produced_by"
    COMPANY_SOURCE ||--o{ JOB_LISTING : "sourced_from"

    USER {
        int id PK
        string email UK
        string password_hash
        datetime created_at
        boolean is_active
        datetime last_login_at
    }

    COMPANY {
        int id PK
        string name
        string normalized_name
        string website
        string domain UK
        string industry
        string location
        int employee_count
        json tech_stack
        string hiring_status
        datetime enriched_at
        datetime created_at
        datetime updated_at
        text description
        string logo_url
    }

    ENRICHMENT_JOB {
        int id PK
        int user_id FK
        int company_id FK "nullable"
        string status
        string input_company_name
        string task_id
        text error_message "nullable"
        json missing_sections "nullable"
        int retry_count
        datetime created_at
        datetime started_at "nullable"
        datetime completed_at "nullable"
        datetime timeout_at
    }

    COMPANY_SOURCE {
        int id PK
        int company_id FK
        string source_url
        string source_type
        datetime retrieved_at
        int job_id FK "nullable"
    }

    JOB_LISTING {
        int id PK
        int company_id FK
        string title
        string location "nullable"
        string url
        int source_id FK "nullable"
        boolean is_verified
        datetime posted_at "nullable"
        datetime retrieved_at
        int job_id FK "nullable"
        boolean is_active
    }

    USER_COMPANY {
        int id PK
        int user_id FK
        int company_id FK
        datetime saved_at
    }
```

## Future Direction

- More reliable company research and enrichment.
- Structured company intelligence with source provenance.
- Company technology-stack discovery.
- Hiring and career information discovery.
- Improved search and filtering.
- Scalable background processing.

## Project Philosophy

SmashUp is being built as a practical learning and engineering project, with an emphasis on understanding backend architecture, distributed task processing, database reliability, and real-world application development.

The objective is not just to build features, but to understand how the systems behind them work.

---

**Status:** Work in Progress  
**Repository:** [habeeiiyy/SmashUp](https://github.com/habeeiiyy/SmashUp)