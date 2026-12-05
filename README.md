# SmashUp 🚀

> **Something greater is in the making.**

SmashUp is evolving.

What started as a project is now becoming something bigger. I'm transforming SmashUp into an AI-powered Company Intelligence Platform designed to make company research, discovery, and opportunity exploration smarter and more accessible.

I'm rethinking the architecture, rebuilding the foundation, and exploring what's possible with modern backend engineering and AI technologies.

### What's coming?
- AI-powered company research and enrichment.
- Structured company intelligence and technology insights.
- Verified job opportunities from trusted official sources.
- Natural-language company discovery and search.
- Intelligent market research and startup idea validation.

### Current Status

🚧 **Under Development — Major Transformation**

I'm currently redesigning the architecture and rebuilding SmashUp from the ground up. Existing features may be unavailable or change significantly during this transition.

### The Vision

Not just another directory.

I want to build something that helps people understand companies, discover opportunities, and explore the startup ecosystem more intelligently.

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

```mermaid
erDiagram
    USER ||--o{ ENRICHMENT_JOB : "creates"
    COMPANY ||--o{ ENRICHMENT_JOB : "tracked_by"
    COMPANY ||--o{ COMPANY_SOURCE : "evidenced_by"

    USER {
        int id PK
        string email
        string password
        datetime created_at
    }

    COMPANY {
        int id PK
        string name
        string website
        string industry
        string location
        int employee_count
        json tech_stack
        string hiring_status
        datetime enriched_at
    }

    ENRICHMENT_JOB {
        int id PK
        int user_id FK
        int company_id FK "nullable"
        string status
        string task_id
        string error_message
        datetime created_at
        datetime completed_at
    }

    COMPANY_SOURCE {
        int id PK
        int company_id FK
        string source_url
        string source_type
        datetime retrieved_at
    }
```



**Something greater is coming. Stay tuned.**