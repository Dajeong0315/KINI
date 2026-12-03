-- Only the user-approved accounts, profiles and current stock are copied.
-- Recommendations, cooking, meals and historical events stay in the archive.
RESET ROLE;
SET LOCAL search_path = kini_private, pg_catalog;

INSERT INTO kini_private.accounts(id,login_name,password_hash,household_name,active,settings,consents)
SELECT a.id,a.login_name,a.password_hash,h.name,a.active,
 jsonb_build_object('legacy_household_id',h.id),
 coalesce((SELECT jsonb_agg(jsonb_build_object('purpose',c.purpose_code,'version',c.notice_version,
  'decision',c.decision,'decided_at',c.decided_at) ORDER BY c.decided_at,c.id)
  FROM kini_private_archive_20261202.consent_records c WHERE c.household_id=h.id),'[]'::jsonb)
FROM kini_private_archive_20261202.local_accounts a
JOIN kini_private_archive_20261202.account_households ah ON ah.account_id=a.id
JOIN kini_private_archive_20261202.households h ON h.id=ah.household_id;

INSERT INTO kini_private.members(id,account_id,name,age,profile,allergy_status,allergies,preferences,nutrition_targets,reminder_settings)
SELECT md5('kini:v2:member:'||m.id)::uuid,ah.account_id,m.name,m.age,
 jsonb_strip_nulls(jsonb_build_object('legacy_member_id',m.id,'height_cm',m.height_cm,
  'weight_kg',m.weight_kg,'activity_level',m.activity_level,'reference_sex',m.reference_sex,
  'allergy_confirmed_at',m.allergy_confirmed_at)),
 CASE WHEN coalesce(jsonb_array_length(a.items),0)>0 THEN 'declared' ELSE coalesce(m.allergy_status,'unknown') END,
 coalesce(a.items,'[]'::jsonb),
 jsonb_build_object('food',coalesce(p.items,'[]'::jsonb),'health_constraints',coalesce(hc.items,'[]'::jsonb)),
 coalesce(nt.items,'{}'::jsonb),coalesce(rs.items,'{}'::jsonb)
FROM kini_private_archive_20261202.members m
JOIN kini_private_archive_20261202.account_households ah ON ah.household_id=m.household_id
LEFT JOIN LATERAL (SELECT jsonb_agg(DISTINCT ingredient ORDER BY ingredient) items
 FROM kini_private_archive_20261202.member_allergies WHERE member_id=m.id) a ON true
LEFT JOIN LATERAL (SELECT jsonb_agg(jsonb_build_object('kind',kind,'value',value) ORDER BY kind,value) items
 FROM kini_private_archive_20261202.member_preferences WHERE member_id=m.id) p ON true
LEFT JOIN LATERAL (SELECT jsonb_agg(jsonb_build_object('kind',kind,'value',value) ORDER BY kind,value) items
 FROM kini_private_archive_20261202.member_health_constraints WHERE member_id=m.id) hc ON true
LEFT JOIN LATERAL (SELECT jsonb_object_agg(nutrient,jsonb_build_object('amount',amount,
 'unit',CASE nutrient WHEN 'energy_kcal' THEN 'kcal' WHEN 'sodium_mg' THEN 'mg' ELSE 'g' END,'source',source_type)) items
 FROM kini_private_archive_20261202.member_nutrition_targets WHERE member_id=m.id) nt ON true
LEFT JOIN LATERAL (SELECT jsonb_object_agg(meal_slot,jsonb_build_object('enabled',true,'time',local_meal_time)) items
 FROM kini_private_archive_20261202.meal_reminder_settings WHERE member_id=m.id) rs ON true;

INSERT INTO kini_private.inventory_items(id,account_id,ingredient_id,name,quantity,unit,weight_info,
 expires_on,storage_location,received_at,opened_at)
SELECT md5('kini:v2:stock:'||s.id)::uuid,ah.account_id,NULL,
 coalesce(nullif(btrim(s.product_name),''),nullif(btrim(s.original_name),''),i.name),s.quantity,s.unit,
 jsonb_build_object('status',CASE WHEN s.weight_status IN ('exact','estimated') AND s.quantity_g IS NOT NULL
  THEN s.weight_status ELSE 'unknown' END,
 'grams',CASE WHEN s.weight_status IN ('exact','estimated') THEN s.quantity_g ELSE NULL END,
 'source',coalesce(s.quantity_source,'legacy_record'),
 'legacy',to_jsonb(s)-'household_id'),
 CASE WHEN pg_input_is_valid(coalesce(nullif(s.use_by,''),nullif(s.expiry_date,'')),'date')
  THEN coalesce(nullif(s.use_by,''),nullif(s.expiry_date,''))::date END,
 nullif(btrim(s.storage_location),''),
 CASE WHEN pg_input_is_valid(nullif(s.received_at,''),'timestamp with time zone')
  THEN s.received_at::timestamptz END,
 CASE WHEN pg_input_is_valid(nullif(s.opened_at,''),'timestamp with time zone')
  THEN s.opened_at::timestamptz END
FROM kini_private_archive_20261202.inventory_items s
JOIN kini_private_archive_20261202.account_households ah ON ah.household_id=s.household_id
LEFT JOIN kini_private_archive_20261202.ingredients i ON i.id=s.ingredient_id;

-- Original numeric IDs are retained in structured provenance; UUID mappings are
-- deterministic. A common ingredient ID is not invented by matching names.
INSERT INTO kini_private.operation_logs(category,event_name,status,details)
VALUES('migration','private_eight_table_cutover','success',jsonb_build_object(
 'version','20261202_private_eight_v1','archive','kini_private_archive_20261202',
 'copied',jsonb_build_array('accounts','members','inventory_items'),
 'common_ingredient_link','pending_review',
 'account_count',(SELECT count(*) FROM kini_private.accounts),
 'member_count',(SELECT count(*) FROM kini_private.members),
 'stock_count',(SELECT count(*) FROM kini_private.inventory_items)));
