# Phase2Cancellation
Store Data and Information of TMNAS Phase 2 Cancellation

====== Update Flow ======

1. Run build_flow.py to get a new dropdown_core.json and dropdown_wrapper.json
2. copy data in .\Phase2Cancellation\dropdown_core.json to .\Phase2Cancellation\refactored_export_source\flows\Flow-Cancellation_Custom_Core_Flow_V44-b87e2988-f94c-4642-b298-16fed14109d5-20261208_1929.json
3. Run refactor_export.py to get .\Phase2Cancellation\refactored_export\flows\Flow-Cancellation_Custom_Core_Flow_V44-b87e2988-f94c-4642-b298-16fed14109d5-20261218_1958.json
4. Compare .\Phase2Cancellation\refactored_export\flows\Flow-Cancellation_Custom_Core_Flow_V44-b87e2988-f94c-4642-b298-16fed14109d5-20261218_1958.json WITH .\Phase2Cancellation\Flow-Cancellation_DEV_V44_PT3_14_v3\flows\Flow-Cancellation_Custom_Core_Flow_V44-b87e2988-f94c-4642-b298-16fed14109d5-20261218_1958.json 


====== Sources ======
ModelReleaseLayout = Store Classification Model,Identification Model, Release, Layout
SalesForceSupportDocs = Store resources for Salesforce
SampleDocuments = Store All Sample Documents