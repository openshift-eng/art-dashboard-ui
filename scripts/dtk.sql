SELECT nvr, assembly, `group` as stream, end_time, arches, CURRENT_TIMESTAMP() AS exported,
 CONCAT('https://art-build-history-art-build-history.apps.artc2023.pc3z.p1.openshiftapps.com/build?nvr=',
        nvr, '&record_id=', record_id, '&group=', `group`, '&outcome=success&type=image') AS url,
 ARRAY(SELECT rpm FROM UNNEST(installed_rpms) rpm
       WHERE REGEXP_CONTAINS(rpm, r'^kernel(-rt)?-devel-[0-9]')) AS kernels
FROM (
 SELECT * FROM `openshift-art.events.builds`
 WHERE start_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 180 DAY)
 AND name IN ('driver-toolkit', 'driver-toolkit-rhel10') AND engine='konflux' AND artifact_type='image'
 AND REGEXP_CONTAINS(`group`, r'^openshift-[0-9]+\.[0-9]+$')
 QUALIFY ROW_NUMBER() OVER (
   PARTITION BY COALESCE(NULLIF(build_id,''),NULLIF(build_pipeline_url,''),record_id)
   ORDER BY ingestion_time DESC,end_time DESC,record_id DESC)=1
)
WHERE outcome='success'
ORDER BY end_time DESC LIMIT 5000
