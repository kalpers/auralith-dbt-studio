select
    customer_id,
    nullif(trim("customer name"), '') as customer_name,
    email,
    upper(state) as state,
    "zip code" as zip_code,
    "signup date" as signup_date
from {{ ref('Shop_customers') }}
