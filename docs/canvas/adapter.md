# Data/control integration API
The frontend consumes normalized, scope-specific, redacted read projections. It does not fetch or authorize. Integrate latest-main actual adapter, not synthetic fixture.

Example:
    import {mountDashboard} from './sarratum/dashboard.mjs';
    const app = mountDashboard(root, {
      snapshot: adaptAuthoritativeSnapshot(currentValidatedReadModel),
      scopes: authorisedScopes,
      onScopeChange(id) { existingController.requestScope(id); },
      onNavigate(view) { existingController.reconcileRoute(view); },
      mountNative(slot, context) {
        return existingController.mountControlIsland(slot, context);
      },
      chat: existingConversationAdapter
    });
    app.update(adaptAuthoritativeSnapshot(nextValidatedReadModel));
    app.replaceScope(adaptAuthoritativeSnapshot(newScopeReadModel));
    app.notifyEvent({id,scopeId,scopeKind,from,to,label,evidence});
    app.destroy();

Illustrative existing-controller names, not current-main API assertions. Use existing backlog/release/milestone/requirement/traceability, gates, agents, sessions, CI and central usage models. Redact server-side; never display raw secret/claim payloads. Release coverage deduplicate canonical leaves; unresolved -> null/null. Explicit relationships only. Use existing metric definitions.

Envelope schema sarratum.dashboard/v2, scope {kind:'operations'|'workspace',id,label}, revision safe integer monotonic within scope, freshness current/stale/unavailable/simulated, source provenance. Views by routes exported from dashboard.mjs, each title, description, metrics, charts, tables. Each collection record has stable id, kind (engineering, ai_usage, ai_cost, ai_provider_model), evidence nonempty source reference. Chart rows inherit chart classification; adapter must pre-redact rows before supplying. No workspace AI data or usage view, including exceptions. Table columns [{key,label}], rows {id,kind,evidence,...redacted permitted fields}; source IDs stable. Local sort/filter on returned records; retain native server paging if needed, label partial results.

Metrics {id,label,value:number|null,unit,availability,kind,evidence,note?,numerator?,denominator?}; zero denominator null, ratio exact. Releases {id,title,status,verified:number|null,linked:number|null,...}; agents {id,name,role,status,...}; exceptions {id,title,description,severity,route?,...}; allocation [{id,label,value,...}] exact nonnegative leaf counts.

Chart spec {id,family,caption,kind,evidence,note,unit?,rows,edges?}. Exact chart table always reachable. A/B numerator/denominator integers or both null. C/G row nodes and explicit edges {from,to,kind:'prerequisite'|'membership',evidenceRef}; G forest only no cycles or multiple parents, C many-to-many. D semantics='allocation', count rows; operational activity via notifyEvent only. E UTC YYYY-MM-DD/value number|null. F row/column/value number|null, absent cell distinct from zero. H value/unit compare same unit, separate cost currencies. Bounds A1, B/H18, C18 nodes, D8, E40, F6x12 and <=64 cells, G30, edges <=100. More records: label selected subset, retain full exact table or native paging. Never silently truncate.

Conversation getState returns {threads:[{id,title}],messages:[{role,author,text}],processing:boolean,status:string}; subscribe(fn) returns cleanup; select(id) and send(text) use existing authorized controller. Native detailed interactions take precedence. No second transport or permission grant.
