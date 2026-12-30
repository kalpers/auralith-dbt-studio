select
    customer_id,
    nullif(trim(customer_name), '') as customer_name,
    email,
    upper(state) as state,
    zip_code,
    signup_date
from {{ ref('Shop_customers') }}
